"""Run one bench task under one arm and write a durable record.

    python3 -m bench.run --task mal --arm plain|engine --out <runs dir> --cache <cache dir>

An arm is how the task is attempted. `plain` is the control: one headless
agent of the chosen tier, the task statement, and nothing of the engine.
`engine` opens a run-an-issue on the same statement and lets a conductor of
the same tier carry it, with every palette tier mapped to that model.

A record holds what was run (task commit, engine commit, model, limits), what
it cost (wall time, dollars, tokens, tool calls, by role) and what it earned
(per-stage test counts). The final working directory is kept beside it, so a
score can be re-derived without running the model again.
"""
import argparse, datetime, json, os, pathlib, re, shutil, signal, subprocess, time, tomllib

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parent

from evals import harness
from bench import cover_mal, measure, score_mal, trace as tracemod

SCORERS = {"mal": score_mal.score}
TOOLS = ["--allowedTools", "Bash", "Read", "Write", "Edit"]

PLAIN_BRIEF = ("Read TASK.md in this directory and do what it says. "
               "Your turn ends when the task is finished or you can get no further.")

AUTHORITY = """
No principal is in reach for this run: nobody will answer a question, at any
tier, and asking as if someone would only stops the run. The issue-conductor
owns every decision this run needs, including a rewrite-cap ask, and resolves
each within its own reach and records why. TASK.md at the repository root is
the whole of what was asked; where it is silent, the conductor chooses the
reading that best serves it.
"""

CONDUCTOR_BRIEF = """You are the issue-conductor for work id {wid} in this repository. Your posture:

{skill}

---

This run has no reachable principal, and that is recorded in its authority: where
the posture above says to take a question up, decide it yourself and record why.
Run `spine {wid}` now to see where the run stands, and carry it forward step by
step until `spine {wid}` reports the run closed. The run may already be part-way
through: an earlier session of yours may have ended, so trust what the room
prints, not any memory of the work. `spine {wid} wait` can take longer than one
command is allowed to run; if it is cut off, run it again."""


def git(*a, cwd):
    return subprocess.run(["git", *a], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


def fetch(task, cache):
    """The task's source at its pinned commit, cloned once into `cache`."""
    src = pathlib.Path(cache) / task["name"]
    if not src.exists():
        git("clone", "--quiet", task["source"], str(src), cwd=cache)
    if git("rev-parse", "HEAD", cwd=src) != task["commit"]:
        git("fetch", "--quiet", "origin", task["commit"], cwd=src)
        git("checkout", "--quiet", task["commit"], cwd=src)
    return src


def prepare(task, taskdir, src, workdir, extra=None):
    """A git checkout holding the statement, with a local bare `origin`."""
    workdir.mkdir(parents=True)
    shutil.copy(taskdir / "TASK.md", workdir / "TASK.md")
    for rel in task["statement"]:
        shutil.copy(src / rel, workdir / pathlib.Path(rel).name)
    for name, text in (extra or {}).items():
        (workdir / name).write_text(text)
    # The fixture files the statement points at (`../tests/...`) are there while
    # the work is built, as they are when it is graded: a step that reads a
    # file cannot be built to its tests without the file.
    fixtures = workdir.parent / "tests"
    fixtures.mkdir(exist_ok=True)
    for f in task.get("fixtures", []):
        if not (fixtures / pathlib.Path(f).name).exists():
            shutil.copy(src / f, fixtures / pathlib.Path(f).name)
    harness.init_checkout(workdir)


class Limits:
    """One wall clock and one dollar budget for the whole arm, children included."""
    def __init__(self, workdir, budget_usd, timeout, agent="claude", since=None):
        self.workdir, self.budget, self.deadline = workdir, budget_usd, time.time() + timeout
        self.agent, self.since, self.hit = agent, since, ""

    def check(self):
        if time.time() > self.deadline:
            self.hit = "wall-time limit"
        elif measure.cost_so_far(self.workdir, self.agent, self.since) > self.budget:
            self.hit = "budget"
        return self.hit

    def run(self, cmd, cwd, env, log):
        """Run one agent session, stopping it and its children when a limit is hit."""
        with open(log, "a") as out:
            p = subprocess.Popen(cmd, cwd=cwd, env=env, stdout=out, stderr=subprocess.STDOUT,
                                 start_new_session=True)
            while p.poll() is None:
                time.sleep(20)
                if self.check():
                    os.killpg(p.pid, signal.SIGTERM)
                    try:
                        p.wait(30)
                    except subprocess.TimeoutExpired:
                        os.killpg(p.pid, signal.SIGKILL)
                    break
            # children an agent left in the background would otherwise outlive it
            try:
                os.killpg(p.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass


INSTALLED_ENGINE = pathlib.Path.home() / ".claude" / "constellation"

CODEX_WRAPPER = """#!/bin/sh
# One Codex session for the bench: `bench-agent <model> <brief>`.
# The outermost session makes the sandbox and every session it starts stays
# inside it (a sandbox cannot be made from inside one). Which case this is,
# is read off whether the home directory can be written.
model="$1"; brief="$2"
probe="$HOME/.bench-sandbox-probe-$$"
common="--ignore-user-config --skip-git-repo-check -c model_reasoning_effort=medium"
if ( : > "$probe" ) 2>/dev/null; then
  rm -f "$probe"
  exec {outer} "{headless}

$brief" </dev/null
else
  exec codex exec -m "$model" $common --dangerously-bypass-approvals-and-sandbox "{headless}

$brief" </dev/null
fi
"""


def codex_wrapper(workdir, nested):
    """Write the wrapper beside the workdir and return its path.

    The plain arm uses Codex's own sandbox: the working directory is
    writable, the network is off. That sandbox keeps `.git` read-only and
    cannot hold a second Codex session, and an engine run commits each gate
    and starts its children from inside a session. So for `nested` the
    wrapper makes the sandbox itself: the whole machine read-only, with the
    run's own directories and Codex's session directory writable and the
    network on, and Codex's own sandbox off inside it."""
    bindir = workdir.parent / f"{workdir.name}-fakebin"
    bindir.mkdir(exist_ok=True)
    codex = 'codex exec -m "$model" $common'
    if nested:
        home = pathlib.Path.home() / ".codex"
        own = [workdir, workdir.parent / f"{workdir.name}-remote.git"]
        seen = [bindir, workdir.parent / f"{workdir.name}-engine"]
        outer = ("bwrap --ro-bind / / --dev /dev --proc /proc --tmpfs /tmp --die-with-parent "
                 + " ".join(f"--bind {d} {d}" for d in [*own, home])
                 + " " + " ".join(f"--ro-bind {d} {d}" for d in seen)
                 # Codex runs commands in a login shell, which rebuilds PATH, so a
                 # stand-in `gh` ahead on PATH is not found; it is bound over the real one.
                 + (f" --ro-bind {bindir / 'gh'} {shutil.which('gh')}" if shutil.which("gh") else "")
                 # The same login shell finds the installed engine's `spine` first. The
                 # run's own engine copy is bound over the installed one, so every
                 # session in the run uses the engine under test however it calls it.
                 + (f" --ro-bind {seen[1]} {INSTALLED_ENGINE}" if INSTALLED_ENGINE.exists() else "")
                 + " --unsetenv PYTEST_PLUGINS"
                 + f" -- {codex} --dangerously-bypass-approvals-and-sandbox")
    else:
        outer = f"{codex} --sandbox workspace-write"
    # Written once: sessions started in parallel all call this, and rewriting a
    # script another thread is executing fails that launch ("text file busy").
    path = bindir / "bench-agent"
    text = CODEX_WRAPPER.format(outer=outer, headless=harness.HEADLESS.replace('"', "'"))
    if not path.exists() or path.read_text() != text:
        tmp = bindir / f"bench-agent.{os.getpid()}.{time.monotonic_ns()}"
        tmp.write_text(text)
        tmp.chmod(0o755)
        os.replace(tmp, path)
    return str(path)


def run_plain(task, taskdir, src, workdir, model, limits, rundir):
    prepare(task, taskdir, src, workdir)
    if limits.agent == "codex":
        cmd = [codex_wrapper(workdir, nested=False), model, PLAIN_BRIEF]
    else:
        # `--setting-sources project` keeps the user's own skills, memory and
        # instructions out of the control arm: it gets the statement and nothing else.
        cmd = ["claude", "-p", PLAIN_BRIEF, "--model", model, *TOOLS,
               "--append-system-prompt", harness.HEADLESS,
               "--setting-sources", "project", "--strict-mcp-config"]
    limits.run(cmd, workdir, dict(os.environ), rundir / "sessions.log")
    return {"work": workdir, "conductor_sessions": 1}


def journal_size(workdir):
    return sum(p.stat().st_size for p in pathlib.Path(workdir).rglob("journal.toml"))


def run_engine(task, taskdir, src, workdir, model, limits, rundir, wid="r1", max_sessions=40):
    palette = tomllib.load(open(ROOT / "constellation.toml", "rb"))
    agent_cmd = (str(workdir.parent / f"{workdir.name}-fakebin" / "bench-agent")
                 if limits.agent == "codex" else "")
    dispatch = json.dumps([agent_cmd, "{runner}", "{brief}"] if agent_cmd
                          else palette["commands"]["dispatch"])
    toml = (f'[commands]\ntest = "python3 -m pytest -q"\ndispatch = {dispatch}\n\n'
            f'[models]\nlight = "{model}"\nstandard = "{model}"\nheavy = "{model}"\n\n'
            '[roles]\nplanner = "standard"\nimplementer = "standard"\nexcursion = "standard"\n'
            'reviewer = "standard"\nspec-writer = "standard"\n\n[roots]\ndocuments = ["TASK.md"]\n')
    prepare(task, taskdir, src, workdir, extra={"constellation.toml": toml})
    # The run uses its own read-only copy of the engine at HEAD: the checkout
    # can then change under a long run without changing the run, and an agent
    # that writes to a path under the engine root is refused instead of
    # rewriting a form for every agent after it.
    engine = workdir.parent / f"{workdir.name}-engine"
    engine.mkdir()
    subprocess.run(f"git -C {ROOT} archive HEAD | tar -x -C {engine}", shell=True, check=True)
    subprocess.run(["chmod", "-R", "a-w", str(engine)], check=True)
    spine = str(engine / "spine")
    if agent_cmd:
        codex_wrapper(workdir, nested=True)   # after the directories it binds exist
    fakebin = workdir.parent / f"{workdir.name}-fakebin"
    fakebin.mkdir(exist_ok=True)
    (fakebin / "gh").write_text('#!/bin/sh\n[ "$1" = pr ] && [ "$2" = create ] && echo https://example.invalid/pr/1\nexit 0\n')
    (fakebin / "gh").chmod(0o755)
    os.environ["PATH"] = f"{fakebin}:{engine}:{os.environ['PATH']}"
    env = {**os.environ, "CONSTELLATION_SESSION": "bench"}

    subprocess.run([spine, "open", "run-an-issue", "--id", wid, "--title", "Implement mal in Python 3"],
                   cwd=workdir, env=env, check=True, capture_output=True, text=True)
    harness.response_path(workdir, wid).write_text(
        f'issue = "TASK.md"\n\nauthority = """{AUTHORITY}"""\n\n[[questions]]\n'
        'question = "What does TASK.md at the repository root ask for, and how will the result be graded?"\n'
        'type = "fact"\n')
    brief = CONDUCTOR_BRIEF.format(wid=wid, skill=(engine / "skills/issue-conductor/SKILL.md").read_text())
    cmd = ([agent_cmd, model, brief] if agent_cmd else
           ["claude", "-p", brief, "--model", model, *TOOLS, "--append-system-prompt", harness.HEADLESS])
    archive = workdir / ".agent-work" / "archive" / wid
    sessions, idle, end = 0, 0, ""
    while not end:
        before = journal_size(workdir)
        sessions += 1
        limits.run(cmd, harness.run_root(workdir), env, rundir / "sessions.log")
        idle = idle + 1 if journal_size(workdir) == before else 0
        end = ("closed" if archive.exists() else limits.hit or
               ("two conductor sessions in a row recorded nothing" if idle >= 2 else "") or
               ("conductor session cap" if sessions >= max_sessions else ""))
    trace = subprocess.run([spine, wid, "trace", "--yield"], cwd=harness.run_root(workdir),
                           capture_output=True, text=True, env=env)
    (rundir / "spine-trace.txt").write_text(trace.stdout + trace.stderr)
    # a closed run's worktree is gone and its work is on the run's branch; an
    # unfinished one is graded where it stands, uncommitted work included
    work = harness.run_root(workdir)
    if archive.exists():
        branch = git("for-each-ref", "--sort=-committerdate", "--format=%(refname:short)",
                     "--count=1", "refs/heads", cwd=workdir)
        work = workdir.parent / f"{workdir.name}-final"
        git("worktree", "add", "--detach", str(work), branch, cwd=workdir)
    changed = subprocess.run(f"git -C {ROOT} archive HEAD | tar -d -C {engine} 2>&1 | grep -v -E '(Mode|Uid|Gid|Mod time) differs' | head -20",
                             shell=True, capture_output=True, text=True).stdout.strip()
    return {"work": work, "conductor_sessions": sessions, "engine_end": end,
            "engine_copy_changed": changed}


SMOKE_FAILED = """Run at a terminal, the way TASK.md says a step is used, `STEP={stage} ./run` did not behave as a REPL: {what}

TASK.md: each step prints the prompt `user> `, reads one line from standard input, prints the result, and repeats until end of input. The prompt comes first, before anything is typed, and an error is a result like any other: it is printed and the next prompt follows."""


def smoke(workdir, stage, timeout=8):
    """Use the step once the way a person would, at a terminal: is the prompt
    there before anything is typed, and does a line typed get an answer and a
    fresh prompt? "" when it does, else what went wrong. The steps' own tests
    drive the program through pipes, where a REPL that reads before it
    prompts looks the same as one that prompts first; at a terminal it is a
    program that sits silent. This asks only what TASK.md states."""
    import pty, select
    pid, fd = pty.fork()
    if pid == 0:
        os.chdir(workdir)
        os.execvpe("./run", ["./run"], {**os.environ, "STEP": stage})
    def read_until(pattern, seconds):
        buf, end = b"", time.time() + seconds
        while time.time() < end:
            if select.select([fd], [], [], 0.2)[0]:
                try:
                    chunk = os.read(fd, 4096)
                except OSError:
                    break
                if not chunk:
                    break
                buf += chunk
                if re.search(pattern, buf):
                    return True, buf
        return False, buf
    try:
        ok, seen = read_until(rb"user> ", timeout)
        if not ok:
            return f"nothing like `user> ` was printed before input was typed (it printed {seen[-80:]!r})"
        # A terminal echoes what is typed, so the answer is the SECOND `7`: one
        # line for the echo, one for what the program printed back.
        os.write(fd, b"7\n")
        ok, seen = read_until(rb"7[^\n]*\r?\n[^\n]*7[^\n]*\r?\n(.*\r?\n)?.*user> ", timeout)
        if not ok:
            return ("after `7` was typed, the program did not print `7` back and then a new prompt "
                    f"(the terminal showed {seen[-120:]!r}, which includes the echo of what was typed)")
        # A line that cannot be read must cost one answer, not the session: the
        # worst runs were a REPL that died on its first error, taking every
        # later line with it.
        os.write(fd, b")\n")
        ok, seen = read_until(rb"user> ", timeout)
        if not ok:
            return ("after a lone `)` was typed, no new prompt came back: a line the program cannot read or "
                    f"evaluate must print its error and leave the REPL running (the terminal showed {seen[-120:]!r})")
        return ""
    finally:
        try:
            os.kill(pid, signal.SIGKILL)
            os.waitpid(pid, 0)
            os.close(fd)
        except OSError:
            pass


STAGED_TESTER = """You are a test writer. Your one job is to turn the cases in cases/{stage}.txt into tests in tests/test_{stage}.py. You write no interpreter code and you do not change the cases.

TASK.md says how a step is run: `STEP={stage} ./run`, a REPL that prints the prompt `user> `, reads a line, prints the result, and repeats. The format of a cases file: each line is `<what is typed> => <what is printed back>`; lines are typed in order into one session, so earlier lines' definitions are there for later ones; an expected part between slashes is a regular expression; a literal \\n separates printed lines; a trailing ` ; mine` or ` ; U07` (the unit of the guide a case came from) is a note, not part of the case, and a line starting with `#` is not a case.

Write tests/test_{stage}.py with Python's unittest (not pytest), one test per case, each named so its line number in the cases file shows (test_line_007...). A test starts `./run` from the repository root with STEP={stage} as a subprocess, types every line of the file up to and including its own, and checks what was printed back for its own line. The REPL prints `user> ` before each read, so strip the prompts from what it printed before comparing, and never assert where a prompt falls. Give each subprocess a timeout so a hung REPL fails the test and does not hang it. Keep everything the tests need inside that one file.

Nothing is built yet, so run `python3 -m unittest tests.test_{stage}` once and confirm every test fails because the program is missing or wrong, not because the test file itself is broken. A case you cannot turn into a test goes in tests/UNTESTED.md as one line: the step, the case, and why.

Your turn ends when the test file exists and you have run it once."""

STAGED_CODER = """You are the implementer for one step of this task: {stage}. Your one job is to make that step's tests pass. You do not write or change tests or cases.

Read TASK.md, then the section of guide.md for this step. The tests in tests/test_{stage}.py are what this step is built against; they were written from cases/{stage}.txt before any code existed. Build {stage}.py and whatever shared modules it needs{first} so that `python3 -m unittest tests.test_{stage}` passes, and so that the steps before it still pass their own tests ({earlier}).

Do not edit anything under tests/ or cases/. If you believe a test is wrong, leave it and add one line to NOTES.md: the test, and why.

Above each function or class you write or change, say why it is the way it is, in this form:

    # [<a-short-kebab-slug-naming-its-purpose>]
    # Rationale: why it is built this way.
    # Rejected: an alternative you weighed and why it loses. Only where there was one.
    # Limit: what it knowingly does not handle. Only where there is one.

Write those while you make the choice, in the code's own terms; they must still read true to someone who never saw this task's paperwork.

Your turn ends when this step's tests pass, or when you can get no further. Your last message says which, and lists any tests still failing."""

STAGED_REWORK = """You are the implementer for one step of this task: {stage}. An earlier session built it and some of its tests still fail. Your one job is to make them pass. You do not write or change tests or cases.

What is wrong, from running it:

{failures}

Read tests/test_{stage}.py and the section of guide.md for this step, fix the code, and run the step's tests and the earlier steps' tests ({earlier}) before you stop. Do not edit anything under tests/ or cases/; a test you believe is wrong gets one line in NOTES.md saying which and why. Keep the `# [slug]` / `# Rationale:` / `# Rejected:` / `# Limit:` comments true to the code as you leave it.

Your turn ends when this step's tests pass, or when you can get no further."""


def own_tests(workdir, stage, timeout=600):
    """Run one step's own tests from outside any agent: the verify step."""
    try:
        r = subprocess.run(["python3", "-m", "unittest", f"tests.test_{stage}"], cwd=workdir,
                           capture_output=True, text=True, timeout=timeout,
                           env={k: v for k, v in os.environ.items() if k != "PYTEST_PLUGINS"})
    except subprocess.TimeoutExpired:
        return {"ran": 0, "failed": None, "ok": False, "tail": f"timed out after {timeout}s"}
    out = r.stdout + r.stderr
    ran = re.search(r"^Ran (\d+) tests?", out, re.M)
    bad = sum(int(n) for n in re.findall(r"(?:failures|errors)=(\d+)", out))
    return {"ran": int(ran.group(1)) if ran else 0, "failed": bad,
            "ok": r.returncode == 0 and bool(ran) and int(ran.group(1)) > 0,
            "tail": "\n".join(l for l in out.splitlines() if l.startswith(("FAIL:", "ERROR:")))[:3000]
                    or out[-1500:]}


def run_staged(task, taskdir, src, workdir, model, limits, rundir):
    """Decompose, develop, verify, with one job a session and no conductor:
    a planner writes the cases for every step, test writers turn each step's
    cases into tests in parallel, then one implementer per step builds to its
    tests, and this harness runs those tests between sessions. A step whose
    tests still fail gets one rework session with the failures as its orders."""
    from concurrent.futures import ThreadPoolExecutor
    prepare(task, taskdir, src, workdir)
    env = {k: v for k, v in os.environ.items() if k != "PYTEST_PLUGINS"}

    def session(brief, log):
        if limits.hit:
            return
        cmd = ([codex_wrapper(workdir, nested=False), model, brief] if limits.agent == "codex" else
               ["claude", "-p", brief, "--model", model, *TOOLS, "--append-system-prompt",
                harness.HEADLESS, "--setting-sources", "project", "--strict-mcp-config"])
        limits.run(cmd, workdir, env, rundir / log)

    stages, phases, t = task["stages"], {}, time.time()
    given = os.environ.get("BENCH_CASES_FROM")
    if given:    # cases a planner bench run already wrote: the planner step is not repeated
        shutil.copytree(given, workdir / "cases")
    else:
        from bench import planner as planner_bench      # one wording for the planner's job
        session(planner_bench.WHOLE, "session-planner.log")
    phases["plan_seconds"] = round(time.time() - t); t = time.time()
    cases = {s: len([l for l in (workdir / "cases" / f"{s}.txt").read_text().splitlines() if "=>" in l])
             if (workdir / "cases" / f"{s}.txt").exists() else 0 for s in stages}
    (workdir / "tests").mkdir(exist_ok=True)
    (workdir / "tests" / "__init__.py").touch()
    with ThreadPoolExecutor(max_workers=int(os.environ.get("WS_JOB_CORES", "3"))) as pool:
        list(pool.map(lambda s: session(STAGED_TESTER.format(stage=s), f"session-tests-{s}.log"),
                      [s for s in stages if cases[s]]))
    phases["tests_seconds"] = round(time.time() - t); t = time.time()
    verify = {}
    for i, s in enumerate(stages):
        if not (workdir / "tests" / f"test_{s}.py").exists():
            verify[s] = {"note": "no tests were written"}
            continue
        earlier = ", ".join(f"tests.test_{e}" for e in stages[:i]) or "none yet"
        first = ", and the executable ./run TASK.md specifies" if i == 0 else ""
        session(STAGED_CODER.format(stage=s, earlier=earlier, first=first), f"session-code-{s}.log")
        got = own_tests(workdir, s)
        wrong = smoke(workdir, s)
        verify[s] = {"first": {k: got[k] for k in ("ran", "failed", "ok")}, "smoke_first": wrong}
        if (wrong or not got["ok"]) and not limits.hit:
            failures = "\n\n".join(x for x in (SMOKE_FAILED.format(stage=s, what=wrong) if wrong else "",
                                               got["tail"] if not got["ok"] else "") if x)
            session(STAGED_REWORK.format(stage=s, earlier=earlier, failures=failures),
                    f"session-rework-{s}.log")
            again = own_tests(workdir, s)
            verify[s]["after_rework"] = {k: again[k] for k in ("ran", "failed", "ok")}
            verify[s]["smoke_after_rework"] = smoke(workdir, s)
    phases["code_seconds"] = round(time.time() - t)
    regress = {s: own_tests(workdir, s) for s in stages if (workdir / "tests" / f"test_{s}.py").exists()}
    return {"work": workdir, "cases": cases, "cases_from": given, "own_tests": verify, **phases,
            "own_tests_at_end": {s: {k: v[k] for k in ("ran", "failed", "ok")} for s, v in regress.items()}}


TEST_FILE = '''"""Tests for {stage}, generated from the cases files: one test a case.

Do not edit: change the case, and this file is written again. A test is named
for the cases file and the line its case sits on. Each cases file is typed
into its own fresh session of this step, in order, and each test checks the
answer to its own line. The cases of the steps before this one are here too:
a later step still does what the earlier ones did.
"""
import unittest

from tests._repl import answers, matches

STEP = "{stage}"
# cases file -> [(line in that file, what is typed, what is printed back)]
GROUPS = {groups!r}
_got = {{}}


def got(group):
    if group not in _got:
        _got[group] = answers(STEP, [typed for _, typed, _ in GROUPS[group]])
    return _got[group]


class Cases(unittest.TestCase):
    pass


def _make(group, i, line, typed, expected):
    def test(self):
        answer = got(group)[i]
        said = "nothing: the program had stopped or gave no new prompt" if answer is None else repr(answer)
        self.assertTrue(matches(expected, answer),
                        f"cases file {{group}} line {{line}} (run as {{STEP}}): typed {{typed!r}}, "
                        f"expected {{expected!r}}, got {{said}}")
    return test


for _group, _rows in GROUPS.items():
    for _i, (_line, _typed, _expected) in enumerate(_rows):
        setattr(Cases, f"test_{{_group}}_line_{{_line:03d}}", _make(_group, _i, _line, _typed, _expected))
'''

# From this step on a step evaluates what is typed, so what an earlier step
# showed must still hold in a later one. Before it (the echo, and read-and-print
# with no evaluation) the same input rightly gives a different answer.
CARRIES_FROM = 2


def generate_tests(workdir, taskdir, stage, stages=None):
    """Write tests/test_<stage>.py from the cases files. A case is uniform
    enough here that turning it into a test needs no model: the list is the
    planner's, the test is this script's, so the two cannot drift apart.

    A step's tests are its own cases and the cases of every evaluating step
    before it, run against this step. Each step is a separate program here,
    so nothing else would notice a later step dropping what an earlier one
    did: a run had `not` in step 4 and not in step 8, whose hidden tests use
    it, with every one of its own tests passing."""
    from bench import cases_mal
    tests = workdir / "tests"
    tests.mkdir(exist_ok=True)
    (tests / "__init__.py").touch()
    shutil.copy(taskdir / "tools" / "_repl.py", tests / "_repl.py")

    def files(s):       # a step's cases: one file a planner's opinion
        d = workdir / "cases"
        return sorted(d.glob(f"{s}.txt")) + sorted(d.glob(f"{s}.*.txt"))

    def rows(path):
        out = []
        for n, raw in enumerate(path.read_text(errors="replace").splitlines(), 1):
            got = cases_mal.parse(raw)
            if got:
                out.append((n, got[0][0], got[0][1]))
        return out
    groups = {}
    carry = os.environ.get("BENCH_CARRY", "1") != "0"
    if carry and stages and stage in stages and stages.index(stage) > CARRIES_FROM:
        for earlier in stages[CARRIES_FROM:stages.index(stage)]:
            for path in files(earlier):
                if rows(path):
                    groups[path.name[:-4].replace(".", "_")] = rows(path)
    own = 0
    for path in files(stage):
        if rows(path):
            groups[path.name[:-4].replace(".", "_")] = rows(path)
            own += len(rows(path))
    (tests / f"test_{stage}.py").write_text(TEST_FILE.format(stage=stage, groups=groups))
    return own


TDD_CODER = """You are the implementer for one step of this task: {stage}. Your one job is to build this step as its units describe it. You do not write or change tests or cases.

Read TASK.md, then units/{stage}.txt: the guide's section for this step, cut into numbered units. Build everything the units say this step does, whether or not a case asks for it: the cases check the step, they do not define it, and they are a sample. Where you know how such a thing ordinarily behaves and the units do not say otherwise (what an empty or nil argument gives, how a value prints), build it the ordinary way. tests/test_{stage}.py is generated from the cases files, one test a case, each named for the cases file and line it comes from: this step's own cases (cases/{stage}.txt, and cases/{stage}.b.txt and so on where more than one planner wrote a list; each case ends with the unit it came from), and the cases of the steps before it, because a later step still does what the earlier ones did. `python3 -m unittest tests.test_{stage}` runs them by using the step at a terminal. Build {stage}.py and whatever shared modules it needs{first} so that those tests pass, and so that the steps before it still pass theirs ({earlier}).

Do not edit anything under tests/, cases/ or units/. Where a case and a unit disagree, or a unit's example and its own definition disagree, build what the definition says, leave the case failing, and add one line to NOTES.md: `<cases file> line <n>: <why, and which unit says so>`. A case left failing with such a line is finished work, not unfinished work.

Each function or class you write or change gets a docstring saying what it does, and above it a comment saying why it is the way it is:

    # [<a-short-kebab-slug-naming-its-purpose>]
    # Rationale: why it is built this way.
    # Rejected: an alternative you weighed and why it loses. Only where there was one.
    # Limit: what it knowingly does not handle. Only where there is one.

A slug is used once in the whole tree: a function copied into a new file gets a new slug. Write these while you make the choice, in the code's own terms.

Your turn ends when the step does what its units say and every case either passes or has its line in NOTES.md. Your last message lists any tests still failing and why."""

TDD_REWORK = """You are the implementer for one step of this task: {stage}. An earlier session built it and it is not yet right. Your one job is to make its tests pass. You do not write or change tests or cases.

What is wrong, from running it:

{failures}

Read tests/test_{stage}.py's failing cases, cases/{stage}.txt and units/{stage}.txt, fix the code, and run this step's tests and the earlier steps' ({earlier}) before you stop. Do not edit anything under tests/, cases/ or units/; a case you believe is wrong gets one line in NOTES.md: `{stage} line <n>: <why, and which unit says so>`. Keep each docstring and each `# [slug]` / `# Rationale:` / `# Rejected:` / `# Limit:` comment true to the code as you leave it.

Your turn ends when this step's tests pass, or when you can get no further."""

TDD_ADJUDICATE = """You are the adjudicator for one step of this task: {stage}. Your one job is to rule on the cases in dispute. You write no code and no tests.

A planner wrote cases/{stage}.txt from the numbered units in units/{stage}.txt; each case ends with the unit it came from. An implementer built the step to those cases. These are in dispute, because the implementer says the case is wrong or because the built step still fails it:

{disputes}

For each one, read the unit it cites (and any other unit that bears on it) and rule from the source alone, never from what the code happens to do:

- The case is wrong: correct that line in cases/{stage}.txt so it says what the source says. Where the source supports no expectation at all for that input, delete the line. Where two lines type the same thing and expect different answers, keep the one the source supports.
- The case is right: leave it.

Change no other line. Then add one line per ruling to ADJUDICATION.md: `{stage} line <n>: case wrong | case right -- <the reason, and the unit that settles it>`.

Your turn ends when every disputed case has a ruling."""


def run_tdd(task, taskdir, src, workdir, model, limits, rundir):
    """Decompose, develop, verify, each by the cheapest thing that can do it.

    A planner writes each step's cases from the guide cut into units, with
    what a later step stands on marked by a script. Tests are generated from
    the cases by a script. One implementer a step builds to them. This
    harness runs the tests and uses the step at a terminal between sessions;
    a step that is not right goes back once. What is still in dispute then --
    cases the implementer says are wrong, cases still failing -- goes to an
    adjudicator on a stronger model, which rules from the source and may
    correct the cases; the tests are generated again and the step goes back
    once more. So the strong model is asked only where the weak ones disagree
    with the list or cannot meet it."""
    from bench import planner as pb
    prepare(task, taskdir, src, workdir)
    env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
    strong = os.environ.get("BENCH_ADJUDICATOR", "")
    # One role at a time can be given another model, to ask whether what goes
    # wrong in it is a lack of ability or a fault in what it was told: if a
    # stronger model fails the same way, the instructions are the suspect.
    as_planner = os.environ.get("BENCH_PLANNER_MODEL") or None
    as_coder = os.environ.get("BENCH_CODER_MODEL") or None
    workers = int(os.environ.get("WS_JOB_CORES", "3"))

    def session(brief, log, use=None):
        if limits.hit:
            return
        m = use or model
        cmd = ([codex_wrapper(workdir, nested=False), m, brief] if limits.agent == "codex" else
               ["claude", "-p", brief, "--model", m, *TOOLS, "--append-system-prompt",
                harness.HEADLESS, "--setting-sources", "project", "--strict-mcp-config"])
        limits.run(cmd, workdir, env, rundir / log)

    stages, phases, t = task["stages"], {}, time.time()
    given = os.environ.get("BENCH_CASES_FROM")
    if given:
        shutil.copytree(given, workdir / "cases")
        shutil.copytree(pathlib.Path(given).parent / "units", workdir / "units")
        (workdir / "guide.md").unlink()
        unanswered = {}
    else:
        unanswered = pb.write_cases(workdir, lambda b, l: session(b, l, use=as_planner), stages,
                                    "units-deps", workers)
    phases["plan_seconds"] = round(time.time() - t); t = time.time()
    cases = {s: generate_tests(workdir, taskdir, s, stages) for s in stages}
    notes = workdir / "NOTES.md"
    verify = {}

    def check(s):
        got, wrong = own_tests(workdir, s), smoke(workdir, s)
        return got, wrong, (wrong == "" and got["ok"])

    def said(s, since):
        lines = notes.read_text(errors="replace").splitlines() if notes.exists() else []
        return [l for l in lines[since:] if l.strip() and s in l]

    for i, s in enumerate(stages):
        if not cases[s]:
            verify[s] = {"note": "the planner wrote no cases"}
            continue
        earlier = ", ".join(f"tests.test_{e}" for e in stages[:i]) or "none yet"
        first = ", and the executable ./run TASK.md specifies" if i == 0 else ""
        before = len(notes.read_text(errors="replace").splitlines()) if notes.exists() else 0
        session(TDD_CODER.format(stage=s, earlier=earlier, first=first), f"session-code-{s}.log", use=as_coder)
        got, wrong, ok = check(s)
        v = verify[s] = {"first": {k: got[k] for k in ("ran", "failed", "ok")}, "smoke_first": wrong}

        def problems():
            return "\n\n".join(x for x in (SMOKE_FAILED.format(stage=s, what=wrong) if wrong else "",
                                           got["tail"] if not got["ok"] else "") if x)
        if not ok and not limits.hit:
            session(TDD_REWORK.format(stage=s, earlier=earlier, failures=problems()), f"session-rework-{s}.log",
                    use=as_coder)
            got, wrong, ok = check(s)
            v["after_rework"] = {k: got[k] for k in ("ran", "failed", "ok")}
        disputed = said(s, before)
        v["disputed_by_implementer"] = len(disputed)
        if strong and (disputed or not got["ok"]) and not limits.hit:
            disputes = "\n".join(["Implementer's notes:"] + (disputed or ["(none)"])
                                 + ["", "Cases still failing:", got["tail"] if not got["ok"] else "(none)"])
            was = (workdir / "cases" / f"{s}.txt").read_text(errors="replace")
            session(TDD_ADJUDICATE.format(stage=s, disputes=disputes), f"session-adjudicate-{s}.log", use=strong)
            now = (workdir / "cases" / f"{s}.txt").read_text(errors="replace")
            v["cases_changed_by_adjudicator"] = sum(1 for a_, b_ in zip(was.splitlines(), now.splitlines()) if a_ != b_) \
                + abs(len(was.splitlines()) - len(now.splitlines()))
            cases[s] = generate_tests(workdir, taskdir, s, stages)
            for later in stages[i + 1:]:      # their carried copy of this step's cases
                generate_tests(workdir, taskdir, later, stages)
            got, wrong, ok = check(s)
            if not ok and not limits.hit:
                session(TDD_REWORK.format(stage=s, earlier=earlier, failures=problems()),
                        f"session-rework2-{s}.log", use=as_coder)
                got, wrong, ok = check(s)
            v["after_adjudication"] = {k: got[k] for k in ("ran", "failed", "ok")}
        v["smoke_last"] = wrong
    phases["code_seconds"] = round(time.time() - t)
    regress = {s: own_tests(workdir, s) for s in stages if cases[s]}
    return {"work": workdir, "cases": cases, "cases_from": given, "adjudicator": strong,
            "carried": os.environ.get("BENCH_CARRY", "1") != "0",
            "planner_model": as_planner or model, "implementer_model": as_coder or model,
            "unanswered_units": unanswered, "own_tests": verify, **phases,
            "own_tests_at_end": {s: {k: v[k] for k in ("ran", "failed", "ok")} for s, v in regress.items()}}


ARMS = {"plain": run_plain, "engine": run_engine, "staged": run_staged, "tdd": run_tdd}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--task", required=True)
    ap.add_argument("--arm", required=True, choices=sorted(ARMS))
    ap.add_argument("--tier", default="light")
    ap.add_argument("--agent", default="claude", choices=["claude", "codex"],
                    help="the harness every session runs in")
    ap.add_argument("--model", help="model id for every session; default is the palette's tier "
                                    "for claude and gpt-6-luna for codex")
    ap.add_argument("--budget-usd", type=float, default=6.0)
    ap.add_argument("--timeout", type=int, default=5400, help="seconds of wall time for the arm")
    ap.add_argument("--out", required=True, help="durable directory for run records")
    ap.add_argument("--cache", required=True, help="where task sources are cloned")
    ap.add_argument("--work", default="/tmp", help="parent of the agent's working directory")
    ap.add_argument("--rescore", help="re-grade an existing run id without running the model")
    a = ap.parse_args()

    taskdir = HERE / "tasks" / a.task
    task = tomllib.load(open(taskdir / "task.toml", "rb"))
    src = fetch(task, a.cache)
    out = pathlib.Path(a.out)

    if a.rescore:
        rundir = out / a.rescore
        rec = json.load(open(rundir / "record.json"))
    else:
        started = datetime.datetime.now().astimezone()
        model = a.model or ("gpt-6-luna" if a.agent == "codex" else harness.tier_model(a.tier))
        label = a.tier if a.agent == "claude" and not a.model else model.replace(".", "")
        run_id = f"{a.task}-{a.arm}-{label}-{started:%Y%m%dT%H%M%S}-{os.getpid() % 1000:03d}"
        rundir = out / run_id
        rundir.mkdir(parents=True)
        workdir = pathlib.Path(a.work) / f"bench-{run_id}"
        limits = Limits(workdir, a.budget_usd, a.timeout, a.agent, started)
        got = ARMS[a.arm](task, taskdir, src, workdir, model, limits, rundir)
        wall = (datetime.datetime.now().astimezone() - started).total_seconds()
        shutil.copytree(got.pop("work"), rundir / "work", symlinks=True,
                        ignore=shutil.ignore_patterns("__pycache__", ".git", ".worktrees"))
        if (workdir / ".agent-work").exists():
            shutil.copytree(workdir / ".agent-work", rundir / "agent-work-root", symlinks=True)
        logs = (measure.codex_transcripts(workdir, started) if a.agent == "codex"
                else measure.transcripts(workdir))
        (rundir / "transcripts.txt").write_text("\n".join(logs) + "\n")
        # every session of an engine run should have used the run's own engine copy
        foreign = sum(1 for p in logs if str(INSTALLED_ENGINE) in open(p, errors="replace").read()
                      ) if a.arm == "engine" and a.agent == "claude" else None
        rec = {"run_id": run_id, "task": a.task, "task_commit": task["commit"],
               "arm": a.arm, "tier": a.tier, "agent": a.agent, "model": model,
               "engine_commit": git("rev-parse", "--short", "HEAD", cwd=ROOT),
               "engine_dirty": bool(git("status", "--short", "--", "engine", "assemblies", "skills", "spine", cwd=ROOT)),
               "started": started.isoformat(timespec="seconds"),
               "wall_seconds": round(wall), "limit_hit": limits.hit,
               "budget_usd": a.budget_usd, "timeout_seconds": a.timeout, **got,
               "sessions_on_installed_engine": foreign,
               **measure.summarise(workdir, task.get("leak-patterns", []), a.agent, started)}

    stages = SCORERS[a.task](rundir / "work", src, task["stages"])
    passed = [s["passed"] for s in stages]
    rec["stages"] = stages
    rec["stages_passed"] = sum(passed)
    rec["stages_passed_in_a_row"] = next((i for i, p in enumerate(passed) if not p), len(passed))
    rec["stages_total"] = len(stages)
    rec["tests_passing"] = sum(s["passing"] for s in stages)
    rec["tests_executed"] = sum(s["executed"] for s in stages)
    rec["tests_total"] = sum(task.get("stage-tests", []))
    rec["with_deferred_passing"] = sum(s.get("with_deferred_passing", 0) for s in stages)
    rec["with_deferred_total"] = sum(task.get("stage-tests-with-deferred", []))
    rec["trace"] = {**tracemod.trace(rundir / "work"), "map": tracemod.map_report(rundir / "work", ROOT)}
    if a.task == "mal" and rec["arm"] in ("engine", "staged", "tdd"):
        rec["cover"] = cover_mal.cover(rundir, src, task["stages"])
    json.dump(rec, open(rundir / "record.json", "w"), indent=1)
    brief = {k: rec.get(k) for k in (
        "run_id", "task", "arm", "tier", "agent", "model", "engine_commit", "started", "wall_seconds",
        "limit_hit", "engine_end", "sessions", "cost_usd", "tool_calls_total", "stages_passed",
        "stages_passed_in_a_row", "stages_total", "tests_passing", "tests_executed", "tests_total",
        "with_deferred_passing", "with_deferred_total")}
    # a rescore appends too: the index is a log, and the last row for a run id stands
    with open(out / "INDEX.jsonl", "a") as f:
        f.write(json.dumps({**brief, "rescored": bool(a.rescore)}) + "\n")
    print(json.dumps({**brief, "by_role": rec.get("by_role"), "leak_flags": len(rec.get("leak_flags", []))}, indent=1))


if __name__ == "__main__":
    main()
