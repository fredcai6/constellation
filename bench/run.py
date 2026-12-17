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
import argparse, datetime, json, os, pathlib, re, shutil, signal, subprocess, sys, tempfile, time, tomllib, types

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parent
# Tasks drawn from private repositories live outside this public tree; the
# directory is named by BENCH_TASKS and searched after bench/tasks.
PRIVATE_TASKS = pathlib.Path(os.environ.get(
    "BENCH_TASKS", pathlib.Path.home() / "projects" / "scratch" / "constellation-bench" / "tasks"))


def task_dir(name):
    """Where task `name` is defined: bench/tasks, else the private task directory."""
    here = HERE / "tasks" / name
    return here if here.exists() else PRIVATE_TASKS / name

from evals import harness
from bench import cover_mal, measure, roles as rolesmod, score_mal, score_repo, slices as slicesmod, trace as tracemod
from engine import profiles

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
    """The task's source at its pinned commit, cloned once into `cache`.
    A repo task's source is the local repo itself, read at its pinned commits."""
    if task.get("kind") == "repo":
        return pathlib.Path(task["repo"])
    src = pathlib.Path(cache) / task["name"]
    if not src.exists():
        git("clone", "--quiet", task["source"], str(src), cwd=cache)
    if git("rev-parse", "HEAD", cwd=src) != task["commit"]:
        git("fetch", "--quiet", "origin", task["commit"], cwd=src)
        git("checkout", "--quiet", task["commit"], cwd=src)
    return src


def prepare(task, taskdir, src, workdir, extra=None, statement="ISSUE.md"):
    """A git checkout holding the statement, with a local bare `origin`."""
    workdir.mkdir(parents=True)
    if task.get("kind") == "repo":
        score_repo.snapshot(src, task["base"], workdir)
        shutil.copy(taskdir / statement, workdir / statement)
        (workdir / "TASK.md").write_text(REPO_TASK.format(python=task["python"], statement=statement))
        for name, text in (extra or {}).items():
            (workdir / name).write_text(text)
        harness.init_checkout(workdir)
        if os.environ.get("BENCH_CODE_MAP") == "1":
            code_map(workdir)
        return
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


def code_map(workdir):
    """Build the repository's code map with constellation's cartographer and
    commit it, so an agent starts with the structure instead of reading its way
    to it. See: arXiv 2609.16936 (a repo map: +2.4 points, 6-8% fewer calls)."""
    subprocess.run([sys.executable, "-m", "tools.code_map", "build", "--root", str(workdir),
                    "--artifacts", str(workdir / ".code-map"), "--out", str(workdir / "map")],
                   cwd=ROOT, env={**os.environ, "PYTHONPATH": str(ROOT)}, check=True,
                   capture_output=True, text=True)
    shutil.rmtree(workdir / ".code-map", ignore_errors=True)
    with open(workdir / "TASK.md", "a") as f:
        f.write("\nA code map of this repository is at map/INDEX.md: where each module, class and "
                "function is, and why. Start there before reading code.\n")
    git("add", "-A", cwd=workdir)
    git("commit", "--quiet", "-m", "the code map", cwd=workdir)


REPO_TASK = """# Task

This directory is a checkout of a working repository. {statement} describes a
change to it: make that change, so the repository does what {statement} asks.

- Read the repository's own agent guide and docs first (AGENTS.md, CLAUDE.md,
  README, docs/) where it has them, and follow its conventions.
- The names listed under "Interface the checks use" in {statement} are fixed:
  use them exactly.
- Run Python and the tests with `{python}` (for example
  `{python} -m pytest -q`). Do not install packages.
- Keep the repository's existing tests passing, and add tests for what you
  build. Update the docs the change makes stale.
- The work is graded on the repository as you leave it: commit or not, as
  you like.
"""


class Limits:
    """One wall clock and one dollar budget for the whole arm, children included."""
    def __init__(self, workdir, budget_usd, timeout, agent="claude", since=None):
        self.workdir, self.budget, self.deadline = workdir, budget_usd, time.time() + timeout
        self.agent, self.since, self.hit = agent, since, ""
        # every harness the run has started a session in: the run's own, and a
        # role's where the role table puts it on another model
        self.agents = {agent}

    def check(self):
        if time.time() > self.deadline:
            self.hit = "wall-time limit"
        elif measure.cost_so_far(self.workdir, sorted(self.agents), self.since) > self.budget:
            self.hit = "budget"
        return self.hit

    # [wait-out-usage-cap]
    # Rationale: a provider's usage cap ends a session at once with "usage
    #   limit ... try again at <time>". Tommy (2026-12-02): if a limit is hit,
    #   wait. The session is started again once the cap lifts, and the wait is
    #   added to the wall clock so it does not count against the run.
    def run(self, cmd, cwd, env, log):
        """Run one agent session; started again after a provider's usage cap lifts."""
        for _ in range(12):
            start = pathlib.Path(log).stat().st_size if pathlib.Path(log).exists() else 0
            self._run_once(cmd, cwd, env, log)
            with open(log, errors="replace") as f:
                f.seek(start)
                said = f.read()
            if "usage limit" not in said or self.hit:
                return
            wait = _until_retry(said)
            self.waited = getattr(self, "waited", 0) + wait
            self.deadline += wait
            with open(log, "a") as out:
                out.write(f"\n[bench] usage limit: waiting {wait}s before starting the session again\n")
            time.sleep(wait)

    def _run_once(self, cmd, cwd, env, log):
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


def _until_retry(said, now=None):
    """Seconds until the retry time a usage-cap message names, plus two minutes;
    half an hour where it names none."""
    m = re.search(r"try again at (\d{1,2}):(\d{2})\s*([AP]M)", said)
    if not m:
        return 1800
    now = now or datetime.datetime.now()
    hour = int(m.group(1)) % 12 + (12 if m.group(3) == "PM" else 0)
    at = now.replace(hour=hour, minute=int(m.group(2)), second=0, microsecond=0)
    if at <= now:
        at += datetime.timedelta(days=1)
    return int((at - now).total_seconds()) + 120


INSTALLED_ENGINE = pathlib.Path.home() / ".claude" / "constellation"

# The `local` agent: Claude Code driving a model served on this machine, through
# bench/local_proxy.py (which makes its requests acceptable to the model's chat
# template). The proxy's address is set once the run starts it.
LOCAL = {"url": "", "context": os.environ.get("BENCH_LOCAL_CONTEXT", "120000"),
         # Codex on the shared server: one session in its 64k pool, compacting early
         "codex_window": os.environ.get("BENCH_CODEX_WINDOW", "60000"),
         "codex_compact": os.environ.get("BENCH_CODEX_COMPACT", "45000")}


def local_env():
    """Environment for a Claude Code session on the local model. The context
    cap keeps one session inside the server's shared context pool."""
    return {"ANTHROPIC_BASE_URL": LOCAL["url"], "ANTHROPIC_API_KEY": "local",
            "ANTHROPIC_AUTH_TOKEN": "", "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
            "CLAUDE_CODE_MAX_CONTEXT_TOKENS": LOCAL["context"],
            "CLAUDE_CODE_AUTO_COMPACT_WINDOW": LOCAL["context"]}


def local_wrapper(workdir, task):
    """`bench-local <model> <brief>`: one Claude Code session on the local model,
    in the same sandbox a Codex session of a repo task gets."""
    bindir = workdir.parent / f"{workdir.name}-fakebin"
    bindir.mkdir(exist_ok=True)
    hide, keep = hidden_from(task or {})
    home = pathlib.Path.home()
    hide = [*hide, home / ".claude" / "projects" / "-home-tommy-projects" / "memory"]
    if not (bindir / "gh").exists():
        (bindir / "gh").write_text('#!/bin/sh\nexit 0\n')
        (bindir / "gh").chmod(0o755)
    env = " ".join(f"--setenv {k} '{v}'" for k, v in local_env().items())
    box = ("bwrap --ro-bind / / --dev /dev --proc /proc --tmpfs /tmp --die-with-parent "
           + no_host_services()
           + f"--bind {workdir} {workdir} --bind {home / '.claude'} {home / '.claude'} "
           + (f"--bind {home / '.claude.json'} {home / '.claude.json'} " if (home / '.claude.json').exists() else "")
           + "".join(f"--tmpfs {d} " for d in hide if d.is_dir())
           + "".join(f"--ro-bind {d} {d} " for d in keep)
           + (f"--ro-bind {bindir / 'gh'} {shutil.which('gh')} " if shutil.which("gh") else "")
           + f"--unsetenv PYTEST_PLUGINS {env}")
    path = bindir / "bench-local"
    text = ('#!/bin/sh\nmodel="$1"; brief="$2"\n'
            f'exec {box} -- claude -p "$brief" --model "$model" --allowedTools Bash Read Write Edit '
            f'--append-system-prompt "{harness.HEADLESS.replace(chr(34), chr(39))}" '
            '--setting-sources project --strict-mcp-config </dev/null\n')
    if not path.exists() or path.read_text() != text:
        tmp = bindir / f"bench-local.{os.getpid()}.{time.monotonic_ns()}"
        tmp.write_text(text)
        tmp.chmod(0o755)
        os.replace(tmp, path)
    return str(path)


# The `pi` agent: the Pi coding agent (constellation-pi's pinned SDK) on a
# model served on this machine, over llama.cpp's chat-completions endpoint.
# Pi's own config carries what the proxy did for Codex: the chat template's
# reasoning effort, the model card's sampling and the context window it
# compacts inside. Its system prompt is about 1,600 tokens.
PI_BIN = pathlib.Path.home() / "projects" / "constellation-pi" / "node_modules" / ".bin" / "pi"


def pi_wrapper(workdir, task, model):
    """`bench-pi <model> <brief>`: one Pi session in the repo-task sandbox."""
    bindir = workdir.parent / f"{workdir.name}-fakebin"
    bindir.mkdir(exist_ok=True)
    pidir = workdir.parent / f"{workdir.name}-pi"
    (pidir / "agent").mkdir(parents=True, exist_ok=True)
    (pidir / "sessions").mkdir(exist_ok=True)
    # The label's suffix says how the model thinks: -medium / -low set the
    # template's reasoning effort; -nothink turns thinking off (with the card's
    # non-thinking sampling); -budgetN caps each turn's thinking at N tokens
    # (llama.cpp's per-request thinking_budget_tokens). No suffix: the defaults.
    # Dory (the interactive pair's default model) answers to the server's own alias
    # a model the bench serves itself (Dory, Ornith) answers to the server's alias
    # the label is a known model name, then an optional mode suffix (-medium, -budgetN, ...)
    known = next((k for k in ("qwen-27b", "qwen4", "dory", "ornith") if model == k or model.startswith(k + "-")), None)
    base = {"qwen-27b": "qwen-27b", "qwen4": "local", "dory": "local", "ornith": "local"}.get(known, model)
    mode = model[len(known) + 1:] if known and model != known else ""
    entry = {"id": base, "name": model, "reasoning": mode != "nothink" and known != "dory",
             "contextWindow": int(os.environ.get("BENCH_PI_CONTEXT", "60000")),
             # a turn's thinking and a whole file written in one call share this: at 16k
             # a test writer's turn ran out mid-file and Pi ended the session
             "maxTokens": int(os.environ.get("BENCH_PI_MAX_TOKENS", "32768"))}
    thinking_sampling = {"temperature": 1.0, "top_p": 0.95, "top_k": 20, "min_p": 0.0, "presence_penalty": 0.0}
    # Qwen4's template takes low / high / xhigh and refuses "medium", which is
    # what Pi asks for when the label sets no effort (2026-12-09)
    if mode in ("medium", "low", "high", "xhigh"):
        entry["samplingParams"] = thinking_sampling
        entry["compat"] = {"thinkingFormat": "chat-template", "chatTemplateKwargs": {"reasoning_effort": mode}}
    elif mode == "nothink":
        entry["samplingParams"] = {"temperature": 0.7, "top_p": 0.8, "top_k": 20, "min_p": 0.0,
                                   "presence_penalty": 1.5}
        entry["compat"] = {"thinkingFormat": "chat-template", "chatTemplateKwargs": {"enable_thinking": False}}
    elif mode.startswith("budget"):
        # -budgetN-dflt keeps the server's own sampling instead of the card's
        budget = int(mode[len("budget"):].split("-")[0])
        sampling = {} if mode.endswith("-dflt") else thinking_sampling
        entry["samplingParams"] = {**sampling, "thinking_budget_tokens": budget}
        # Thinking and the answer share a turn's output tokens: a cap equal to
        # the output limit lets a turn spend it all on thinking and act on
        # nothing, and Pi then ends the session (story-exposure, 16k cap,
        # 2026-12-03). The turn keeps 16k past the cap for its answer.
        entry["maxTokens"] = budget + int(os.environ.get("BENCH_PI_MAX_TOKENS", "32768"))
        # only the template's own defaults: Pi sends no effort field of its own
        entry["compat"] = {"thinkingFormat": "chat-template", "chatTemplateKwargs": {}}
    # Pi's bash tool has no default time limit: a script over a whole dataset ran
    # for 2.5 hours and the session waited on it (tennis spec loop, 2026-12-04).
    # Its shell is a wrapper that gives every command a limit, as Codex does;
    # a command cut off exits 124 and the model sees that.
    shell = pidir / "agent" / "bash-with-limit"
    shell.write_text('#!/bin/sh\nexec timeout -k 10 "${BENCH_CMD_TIMEOUT:-1200}" /bin/bash "$@"\n')
    shell.chmod(0o755)
    # Compaction starts while a whole turn's output still fits: with the default
    # 16k reserve a small window ran out mid-turn, and in print mode Pi's overflow
    # recovery stops the whole run (Dory at 54k, 2026-12-04).
    max_out = int(os.environ.get("BENCH_PI_MAX_TOKENS", "32768"))
    (pidir / "agent" / "settings.json").write_text(json.dumps({
        "shellPath": str(shell),
        "compaction": {"reserveTokens": max_out + 8192, "keepRecentTokens": 12000}}))
    (pidir / "agent" / "models.json").write_text(json.dumps({"providers": {"localq": {
        "baseUrl": os.environ.get("BENCH_PI_BASE", "http://localhost:8005/v1"),
        "api": "openai-completions", "apiKey": "local", "models": [entry]}}}, indent=1))
    hide, keep = hidden_from(task or {})
    hide = [*hide, pathlib.Path.home() / ".claude" / "projects" / "-home-tommy-projects" / "memory"]
    if not (bindir / "gh").exists():
        (bindir / "gh").write_text('#!/bin/sh\nexit 0\n')
        (bindir / "gh").chmod(0o755)
    box = ("bwrap --ro-bind / / --dev /dev --proc /proc --tmpfs /tmp --die-with-parent "
           + no_host_services()
           + f"--bind {workdir} {workdir} --bind {pidir} {pidir} "
           + "".join(f"--tmpfs {d} " for d in hide if d.is_dir())
           + "".join(f"--ro-bind {d} {d} " for d in keep)
           + (f"--ro-bind {bindir / 'gh'} {shutil.which('gh')} " if shutil.which("gh") else "")
           + f"--unsetenv PYTEST_PLUGINS --setenv PI_CODING_AGENT_DIR {pidir / 'agent'} --setenv PI_OFFLINE 1")
    path = bindir / "bench-pi"
    text = ('#!/bin/sh\nmodel="$1"; brief="$2"\n'
            f'exec {box} -- {PI_BIN} -p --model "localq/$model" --no-extensions --no-skills '
            f'--no-prompt-templates --no-mcp --no-themes --session-dir {pidir / "sessions"} '
            f'--append-system-prompt "{harness.HEADLESS.replace(chr(34), chr(39))}" '
            '${PI_EXTRA_ARGS:-} -- "$brief" </dev/null\n')
    if not path.exists() or path.read_text() != text:
        tmp = bindir / f"bench-pi.{os.getpid()}.{time.monotonic_ns()}"
        tmp.write_text(text)
        tmp.chmod(0o755)
        os.replace(tmp, path)
    return str(path)


RESUME_AFTER_CUT = """Your last turn ran out of room before you acted. Do not restate your analysis. Make your next action a concrete step: an edit, a new file, or running the tests. Then carry on until the task is done."""


# [resume-cut-turn]
# Rationale: in print mode Pi ends the session when a turn stops on "length",
#   and most failed local-model runs this week were exactly that: a turn of
#   deliberation cut off mid-thought and the whole run lost with nothing
#   written (Dory, Ornith, early Qwen; 2026-12-03..06). A person interrupted
#   mid-sentence is asked to get on with it, not sent home. The session is
#   resumed with one order, up to three times, while the run has time left.
def resume_cut_turns(limits, workdir, task, model, rundir, most=3):
    """Resume the run's newest Pi session while its last turn stopped on length."""
    sessions = workdir.parent / f"{workdir.name}-pi" / "sessions"
    done = 0
    for _ in range(most):
        files = sorted(sessions.glob("*.jsonl"), key=lambda p: p.stat().st_mtime) if sessions.exists() else []
        if not files or limits.check():
            break
        last = None
        for line in open(files[-1], errors="replace"):
            try:
                m = json.loads(line).get("message") or {}
            except ValueError:
                continue
            if m.get("role") == "assistant":
                last = m
        if not last or last.get("stopReason") != "length":
            break
        done += 1
        limits.run(agent_cmd(limits, workdir, task, model, RESUME_AFTER_CUT), workdir,
                   {**os.environ, "PI_EXTRA_ARGS": "--continue"}, rundir / "sessions.log")
    return done


# The run's role table (`--roles`): role -> model id. Empty: every role runs on
# the run's own model.
ROLES = {}


def role_cmd(limits, workdir, task, model, role, brief):
    """The command for one session of `brief` by `role`, on the model the role
    table gives it and the harness that runs that model."""
    agent, role_model = rolesmod.resolve(ROLES, role, limits.agent, model)
    # [claude-unsandboxed]
    # Rationale: a repo task's answer is on this machine, in the source
    #   repository's later commits. Codex and Pi sessions run in a sandbox that
    #   covers it (`hidden_from`); a Claude Code session here has no such
    #   sandbox, so a role moved onto one by the table could read the answer.
    if agent == "claude" and limits.agent != "claude" and (task or {}).get("kind") == "repo":
        raise SystemExit(f"role {role!r} is on {role_model!r}, which runs in Claude Code, and the bench has no "
                         "sandbox for Claude Code on a repo task: put the role on a Codex or local model")
    limits.agents.add(agent)
    return agent_cmd(types.SimpleNamespace(agent=agent), workdir, task, role_model, brief)


def agent_cmd(limits, workdir, task, model, brief):
    """The command for one session of `brief` in `workdir`, in the run's harness."""
    if limits.agent == "codex":
        return [codex_wrapper(workdir, nested=False, task=task), model, brief]
    if limits.agent == "local":
        return [local_wrapper(workdir, task), model, brief]
    if limits.agent == "pi":
        return [pi_wrapper(workdir, task, model), model, brief]
    return ["claude", "-p", brief, "--model", model, *TOOLS, "--append-system-prompt",
            harness.HEADLESS, "--setting-sources", "project", "--strict-mcp-config"]

CODEX_WRAPPER = """#!/bin/sh
# One Codex session for the bench: `bench-agent <model> <brief>`.
# The outermost session makes the sandbox and every session it starts stays
# inside it (a sandbox cannot be made from inside one). Which case this is,
# is read off whether the home directory can be written.
model="$1"; brief="$2"
probe="$HOME/.bench-sandbox-probe-$$"
common="--ignore-user-config --skip-git-repo-check -c model_reasoning_effort=medium{provider}"
if ( : > "$probe" ) 2>/dev/null; then
  rm -f "$probe"
  exec {outer} "{headless}

$brief" </dev/null
else
  exec codex exec -m "$model" $common --dangerously-bypass-approvals-and-sandbox "{headless}

$brief" </dev/null
fi
"""


def hidden_from(task):
    """Directories a repo task's sessions must not see, and what is kept of them.

    The source repo on this machine holds the answer (its later commits, its
    worktrees), and so do the bench's own records. Each is covered by an empty
    directory; the repo's virtualenv is put back, since the work's tests run on it."""
    if task.get("kind") != "repo":
        return [], []
    repo = pathlib.Path(task["repo"])
    hide = [repo, *sorted(repo.parent.glob(repo.name + "-*")), *sorted(repo.parent.glob(repo.name + ".*")),
            pathlib.Path.home() / "projects" / "scratch" / "constellation-bench"]
    keep = [d for d in [repo / ".venv"] if d.exists()]
    return [d for d in hide if d.is_dir()], keep


# [no-host-services]
# Rationale: a read-only bind of the machine still lets a session talk to the
#   host's services over their sockets. Agents building workstation-manager
#   followed its own docs and ran `systemctl --user restart workstation-manager`
#   from inside the sandbox, restarting the real broker twenty times in a day
#   and interrupting a queued job (2026-12-02). The user's runtime directory
#   (the systemd and D-Bus sockets) and Docker's socket are covered, so such a
#   command fails inside the sandbox instead of reaching the machine.
def no_host_services():
    """bwrap arguments that cut a session off from the host's service sockets."""
    run_user = pathlib.Path(f"/run/user/{os.getuid()}")
    out = [f"--tmpfs {run_user}", "--unsetenv DBUS_SESSION_BUS_ADDRESS"]
    # /var/run is a link to /run: bind the one real path
    for sock in sorted({os.path.realpath(p) for p in ("/var/run/docker.sock", "/run/docker.sock")
                        if os.path.exists(p)}):
        out.append(f"--ro-bind /dev/null {sock}")
    return " ".join(out) + " "


def codex_wrapper(workdir, nested, task=None):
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
    hide, keep = hidden_from(task or {})
    if hide and not (bindir / "gh").exists():
        (bindir / "gh").write_text('#!/bin/sh\n[ "$1" = pr ] && [ "$2" = create ] && echo https://example.invalid/pr/1\nexit 0\n')
        (bindir / "gh").chmod(0o755)
    if nested or hide:
        home = pathlib.Path.home() / ".codex"
        own = [d for d in [workdir, workdir.parent / f"{workdir.name}-remote.git"] if d.exists()]
        seen = [bindir, workdir.parent / f"{workdir.name}-engine"]
        outer = ("bwrap --ro-bind / / --dev /dev --proc /proc --tmpfs /tmp --die-with-parent "
                 + no_host_services()
                 + "".join(f"--tmpfs {d} " for d in hide)
                 + "".join(f"--ro-bind {d} {d} " for d in keep)
                 + " ".join(f"--bind {d} {d}" for d in [*own, home])
                 + " " + " ".join(f"--ro-bind {d} {d}" for d in seen if d.exists())
                 # Codex runs commands in a login shell, which rebuilds PATH, so a
                 # stand-in `gh` ahead on PATH is not found; it is bound over the real one.
                 + (f" --ro-bind {bindir / 'gh'} {shutil.which('gh')}" if shutil.which("gh") else "")
                 # The same login shell finds the installed engine's `spine` first. The
                 # run's own engine copy is bound over the installed one, so every
                 # session in the run uses the engine under test however it calls it.
                 + (f" --ro-bind {seen[1]} {INSTALLED_ENGINE}"
                    if INSTALLED_ENGINE.exists() and seen[1].exists() else "")
                 + " --unsetenv PYTEST_PLUGINS"
                 + f" -- {codex} --dangerously-bypass-approvals-and-sandbox")
    else:
        outer = f"{codex} --sandbox workspace-write"
    # Written once: sessions started in parallel all call this, and rewriting a
    # script another thread is executing fails that launch ("text file busy").
    path = bindir / "bench-agent"
    # A local model is reached through the proxy as one more provider; the
    # context it declares makes Codex compact inside the server's pool.
    provider = ("" if not LOCAL["url"] else
                " -c model_provider=localq -c model_providers.localq.name=localq"
                f" -c model_providers.localq.base_url={LOCAL['url']}/v1"
                " -c model_providers.localq.wire_api=responses"
                f" -c model_context_window={LOCAL['codex_window']}"
                f" -c model_auto_compact_token_limit={LOCAL['codex_compact']}")
    text = CODEX_WRAPPER.format(outer=outer, headless=harness.HEADLESS.replace('"', "'"), provider=provider)
    if not path.exists() or path.read_text() != text:
        tmp = bindir / f"bench-agent.{os.getpid()}.{time.monotonic_ns()}"
        tmp.write_text(text)
        tmp.chmod(0o755)
        os.replace(tmp, path)
    return str(path)


def run_plain(task, taskdir, src, workdir, model, limits, rundir):
    # `BENCH_STATEMENT=ask` gives a repo task's one-shot the thin ask in place
    # of the full statement, the control for a spec written from the same ask
    prepare(task, taskdir, src, workdir,
            statement="ASK.md" if os.environ.get("BENCH_STATEMENT") == "ask" else "ISSUE.md")
    if limits.agent in ("codex", "local", "pi"):
        cmd = agent_cmd(limits, workdir, task, model, PLAIN_BRIEF)
    else:
        # `--setting-sources project` keeps the user's own skills, memory and
        # instructions out of the control arm: it gets the statement and nothing else.
        cmd = ["claude", "-p", PLAIN_BRIEF, "--model", model, *TOOLS,
               "--append-system-prompt", harness.HEADLESS,
               "--setting-sources", "project", "--strict-mcp-config"]
    limits.run(cmd, workdir, dict(os.environ), rundir / "sessions.log")
    resumed = resume_cut_turns(limits, workdir, task, model, rundir) if limits.agent == "pi" else 0
    return {"work": workdir, "conductor_sessions": 1, "resumed_after_cut_turn": resumed,
            "statement": "ASK.md" if os.environ.get("BENCH_STATEMENT") == "ask" else "ISSUE.md"}


def repo_palette(src, task, dispatch, model):
    """A repo task's palette: the repo's own, with the bench's dispatch and models.

    The repo's test and map commands, roots and standing rulings stay as its
    owner wrote them; only who runs each role changes."""
    own = subprocess.run(["git", "show", f'{task["base"]}:constellation.toml'], cwd=src,
                         capture_output=True, text=True).stdout
    parsed = tomllib.loads(own) if own else {}
    commands = parsed.get("commands", {})
    lines = ["[commands]",
             f'test = {json.dumps(commands.get("test", task["python"] + " -m pytest -q"))}']
    if "map" in commands:
        lines.append(f'map = {json.dumps(commands["map"])}')
    lines += [f"dispatch = {dispatch}", "",
              "[models]", *(f'{t} = "{model}"' for t in ("light", "standard", "heavy")), "",
              "[roles]", *(f'{r} = "standard"' for r in
                           ("planner", "implementer", "excursion", "reviewer", "spec-writer")), ""]
    # every other table of the repo's palette, verbatim
    keep, section = [], None
    for line in own.splitlines():
        head = line.strip()
        if head.startswith("[") and not head.startswith("[["):
            section = head.strip("[]").split(".")[0].strip()
        if section not in (None, "commands", "models", "roles"):
            keep.append(line)
    if "roots" not in parsed:
        keep += ["[roots]", 'documents = ["TASK.md", "ISSUE.md"]']
    return "\n".join(lines + keep) + "\n"


def journal_size(workdir):
    return sum(p.stat().st_size for p in pathlib.Path(workdir).rglob("journal.toml"))


def run_engine(task, taskdir, src, workdir, model, limits, rundir, wid="r1", max_sessions=40):
    palette = tomllib.load(open(ROOT / "constellation.toml", "rb"))
    agent_cmd = (str(workdir.parent / f"{workdir.name}-fakebin" / "bench-agent")
                 if limits.agent == "codex" else "")
    dispatch = json.dumps([agent_cmd, "{runner}", "{brief}"] if agent_cmd
                          else palette["commands"]["dispatch"])
    python = task.get("python", "python3")
    toml = (f'[commands]\ntest = "{python} -m pytest -q"\ndispatch = {dispatch}\n\n'
            f'[models]\nlight = "{model}"\nstandard = "{model}"\nheavy = "{model}"\n\n'
            '[roles]\nplanner = "standard"\nimplementer = "standard"\nexcursion = "standard"\n'
            'reviewer = "standard"\nspec-writer = "standard"\n\n[roots]\ndocuments = ["TASK.md"]\n')
    if task.get("kind") == "repo":
        toml = repo_palette(src, task, dispatch, model)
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
        codex_wrapper(workdir, nested=True, task=task)   # after the directories it binds exist
    fakebin = workdir.parent / f"{workdir.name}-fakebin"
    fakebin.mkdir(exist_ok=True)
    (fakebin / "gh").write_text('#!/bin/sh\n[ "$1" = pr ] && [ "$2" = create ] && echo https://example.invalid/pr/1\nexit 0\n')
    (fakebin / "gh").chmod(0o755)
    os.environ["PATH"] = f"{fakebin}:{engine}:{os.environ['PATH']}"
    env = {**os.environ, "CONSTELLATION_SESSION": "bench"}

    subprocess.run([spine, "open", "run-an-issue", "--id", wid, "--title", task.get("title", "Implement mal in Python 3")],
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
    # a closed run's worktree is gone, and its journal is read from the checkout
    trace = subprocess.run([spine, wid, "trace", "--yield"],
                           cwd=workdir if archive.exists() else harness.run_root(workdir),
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



SPEC_WRITER = """You are the spec-writer for one change to this repository. Your one job is to write SPEC.md: what the change must do, precisely enough that a builder who reads only SPEC.md builds the right thing and a tester who reads only SPEC.md can check it. You write no code and no tests, and you change no file but SPEC.md.

{statement} says what is wanted. Read it, then read the repository: its agent guide and docs (AGENTS.md, CLAUDE.md, README, docs/) and the code the change touches, so the spec is written in the repository's own terms and fits how it already works.

SPEC.md has these sections:
1. Problem: why the change is needed, in two to five sentences.
2. Clauses: every behaviour the change must have, one numbered clause each (S1, S2, ...). A clause is one checkable statement: given this, doing that, this is what happens. Cover the ordinary path, the edges a user will reach (nothing, empty, too much, a mistake), and what must stay as it is. Where you choose a rule the statement leaves open, say so in the clause with "(our choice)". A clause may be about a part inside the code, where the change is to make that part behave better; every clause still says what is done and what is then seen from outside the part it changes, so that someone can check it without reading how it was built.
3. Out of scope: what this change does not do.
4. Interface: copy the statement's "Interface the checks use" section exactly. Those names are fixed.
5. Docs: which of the repository's docs the change makes stale.

Size it to the change: as many clauses as the behaviour needs and no more. Do not say how to build it beyond the interface. Your turn ends when SPEC.md is written."""

INTENT_WRITER = """You are a test writer. Your one job is to write tests that check this repository does what SPEC.md says, before anyone builds it. You write no code outside tests/intent/, you change no other file, and you do not commit.

Write tests/intent/test_intent.py (more files under tests/intent/ if it grows). One test or more per clause of SPEC.md, named `test_S<n>_<what>` after the clause it checks, with a docstring quoting the clause. Call only what SPEC.md's Interface section names, or the repository's existing public entry points: the builder chooses everything else. Test the behaviour the clause states, through the plainest real use you can, not one particular way of building it.

Run them with `{python} -m pytest -q tests/intent`. Nearly all should fail now, since nothing is built yet; a test that passes now checks something already true, so make sure that is what its clause means. Your turn ends when every clause has its tests."""

BUILDER = """You are the implementer of one change to this repository. SPEC.md says what the change must do: build exactly that. A behaviour SPEC.md does not ask for is not yours to add; a clause it states is not yours to skip.

- Read the repository's agent guide and docs first and follow its conventions.
- Build each clause in the ordinary way such a thing is built in this repository.
- Write tests of your own for the way you built it as you go, and keep them with the repository's other tests.
- Each new definition gets a docstring saying what it does and why it is built this way; say a known limit where there is one.
- Bring the docs SPEC.md lists up to date.
- Run the whole test suite with `{python} -m pytest -q` before you finish. A test that passed before your change and fails now is yours to fix.
- Do not commit.

Your turn ends when every clause is built and the whole suite passes. Your last message lists any clause you could not build and why."""

BUILDER_AGAIN = """You are the implementer of one change to this repository. SPEC.md says what the change must do. Your change is in the working tree. An independent check of it against SPEC.md found the problems below. Fix the work so these hold, then run the whole suite with `{python} -m pytest -q`. Do not commit.

Where you are sure the work already does what a clause says and the check misread it, leave it, and add one line to NOTES.md naming the clause and why.

{problems}

Your turn ends when each problem is fixed or has its line in NOTES.md."""

REVIEWER = """You are a reviewer. Your one job is to compare one change to this repository against SPEC.md, in both directions. You change no file except REVIEW.md, and you do not commit.

`git diff` and `git status` show the change; read it whole. Then write REVIEW.md with three sections:
1. Missing: each clause of SPEC.md the change does not do, or does wrongly. Give the clause number and what you ran or read that shows it.
2. Beyond the spec: each behaviour, option, mode or rewrite the change adds that SPEC.md does not ask for. Leave out tests, docstrings and docs, which are expected.
3. Defects: anything that would break in real use.
Write `none` under a section with nothing in it. Skip style and taste. A reviewer always finds something to say; write only what you would defend with a command or a line of the diff."""


PLAN_RULES = """PLAN.md has two sections:
1. Needs: one line for each clause that cannot be built or checked until another clause holds: `S4 needs S1` or `S7 needs S1, S4`. A clause that stands on the repository as it is has no line.
2. Slices, in build order, one line each: `Slice 1 (S1, S2, S3): <what can be checked once this slice is built>`.

Rules for the slices:
- Every clause of SPEC.md is in exactly one slice.
- Everything a clause needs is in its own slice or an earlier one.
- Clauses that rely on each other are built together. A slice is whole: once it is built its own clauses can be checked, with nothing from a later slice. Do not cut by file or by function, finishing one part of the code before anything uses it.
- A slice is about {hours} hours of work for an engineer who knows this repository. That is the most the builder is handed at once. Make each slice as large as that allows: a change that fits in {hours} hours is one slice, and cutting it further only costs time."""

PLANNER = """You are the planner for one change to this repository. SPEC.md says what the change must do, as numbered clauses. Your one job is to write PLAN.md: the order the clauses are built in, as slices a builder takes one at a time. What is built and how are not yours to decide: you change no clause, you write no code and no tests, and you change no file but PLAN.md.

Read SPEC.md, then the code the change touches, far enough to see which clauses rely on each other and how much work each is.

""" + PLAN_RULES + """

Your turn ends when PLAN.md is written."""

PLANNER_AGAIN = """You are the planner for one change to this repository. SPEC.md says what the change must do, as numbered clauses. PLAN.md gives the order the clauses are built in, as slices a builder takes one at a time. {source} found the problems below. Fix PLAN.md so they no longer hold. You change no clause, you write no code and no tests, and you change no file but PLAN.md.

{problems}

""" + PLAN_RULES + """

Your turn ends when PLAN.md is fixed."""

PLAN_REVIEWER = """You are the plan reviewer for one change to this repository. SPEC.md says what the change must do, as numbered clauses. PLAN.md cuts those clauses into slices a builder takes one at a time. Your one job is to answer one question: is each slice whole? You change no file except PLAN_REVIEW.md.

A slice is whole when the clauses that rely on each other are in it together, and its own clauses can be checked once it is built, with nothing from a later slice. A slice that finishes one file or one function before anything uses it is not whole. Read the code the change touches to see what relies on what. The spec, the size of the slices and the wording are not yours to judge.

Write PLAN_REVIEW.md: one bullet for each slice that is not whole, naming the slice, the clauses, and the line of code or of SPEC.md that shows it. Write `none` if every slice is whole. Write only what you would defend with that line."""

# [orchestrator-on-a-question]
# Rationale: every hand-off between roles is made by the harness, so no agent
#   holds the whole run in its context to pass work along (a conductor that
#   watched every step spent 35-50% of a run's input tokens waiting, mal,
#   2026-12-01). The orchestrator is the one role above the rest, usually on a
#   stronger model, and it is started only with a question a role below could
#   not settle (Tommy, 2026-12-17).
ORCHESTRATOR = """You are the orchestrator for one change to this repository. The roles below you work from SPEC.md and hand their work on without you. You are called only when one of them could not settle something, with one question. Answer that question and nothing more.

{question}

{act}

Then write RULING.md: what you decided and why, in two or three sentences. Change no other file."""


INTERROGATOR = """You are the interrogator for one change to this repository. Your one job is to reach a common understanding of the change with its owner, one question at a time, before anyone writes the spec. You write no code and change no file except QUESTION.md.

ASK.md is the owner's short ask. INTERVIEW.md, where it exists, holds the questions asked so far and the owner's answers. Read the repository's guide, docs and the code the change touches, so you ask only what the code cannot tell you.

Ask in use cases first: what someone will do and see, the edges they will reach, the rules the change must follow, what must stay as it is. Where you are confident what the ask means, state that reading as a yes/no question, so the owner can confirm or correct it. One question at a time, the one whose answer would change the most.

Write your next question, and nothing else, to QUESTION.md. If you and the owner would already describe the change in the same words, write exactly DONE to QUESTION.md instead. Your turn ends when QUESTION.md is written."""

PRINCIPAL = """You are standing in for the owner of a repository, answering questions about a change you want made. What you want is written below as WHAT YOU WANT. Answer the question at the end as the owner would: briefly, plainly, only what was asked, from what you want. Do not volunteer anything beyond the question, and never paste the text below. Where what you want says nothing on the question, say you have not decided and they should choose what fits the repository.

WHAT YOU WANT:
{issue}

THE INTERVIEW SO FAR:
{interview}

THE QUESTION:
{question}"""


# [interview-converges]
# Rationale: the 10-question cap was arbitrary, and tennis hit it with a detail
#   still open (2026-12-14). What matters is where the interview stops on its own
#   and how much of it was over-specification: questions the owner had no view on.
#   The cap is a safety stop now (BENCH_INTERVIEW_MOST, default 40) and the record
#   says whether the interrogator wrote DONE or the cap ended it.
UNDECIDED = re.compile(r"(have not|haven't|not yet) decided|not decided|choose what fits|your call|up to you", re.I)


def interview(task, taskdir, workdir, model, limits, rundir, session, most=None):
    # the stand-in runs on the owner role's model and harness
    owner_agent, owner_model = rolesmod.resolve(ROLES, "owner", limits.agent, model)
    limits.agents.add(owner_agent)
    model = owner_model
    """An interrogator asks the owner's stand-in one question at a time.

    The stand-in holds the full statement and answers only what is asked; the
    interrogator, in the checkout with the thin ask, never sees it. Returns
    the number of questions asked; INTERVIEW.md holds the transcript."""
    issue = (taskdir / "ISSUE.md").read_text()
    most = most or int(os.environ.get("BENCH_INTERVIEW_MOST", "40"))
    log, asked, ended, per = workdir / "INTERVIEW.md", 0, "cap", []
    for _ in range(most):
        t0 = time.time()
        q = workdir / "QUESTION.md"
        q.unlink(missing_ok=True)
        session(INTERROGATOR, role="interrogator")
        question = q.read_text(errors="replace").strip() if q.exists() else ""
        q.unlink(missing_ok=True)
        if not question or question.upper().startswith("DONE"):
            ended = "done" if question else "no question"
            break
        so_far = log.read_text() if log.exists() else "(none yet)"
        # inside the checkout, so the stand-in's session is counted with the run's
        with tempfile.TemporaryDirectory(dir=workdir, prefix=".bench-owner-") as tmp:
            out = pathlib.Path(tmp) / "answer.txt"
            cmd = ["codex", "exec", "-m", model, "--ignore-user-config", "--skip-git-repo-check",
                   "--sandbox", "read-only", "-o", str(out),
                   PRINCIPAL.format(issue=issue, interview=so_far, question=question)]
            # [stand-in-in-run-harness]
            # Rationale: a Pi run's model label (qwen4-high) means nothing to
            #   Claude Code; the stand-in went to `claude -p --model qwen4-high`
            #   and all ten answers of the first Pi interview were its error
            #   string (story-exposure, 2026-12-13). A Pi run's stand-in is a Pi
            #   session on the same model, writing its answer to a file.
            if owner_agent == "pi":
                cmd = agent_cmd(types.SimpleNamespace(agent="pi"), workdir, task, model,
                                cmd[-1] + f"\n\nWrite your answer, and nothing else, to {out}. "
                                "Change no other file.")
            elif owner_agent != "codex":
                cmd = ["sh", "-c", 'claude -p "$1" --model "$2" --setting-sources project '
                       '--strict-mcp-config --output-format text > "$3"', "owner",
                       cmd[-1], model, str(out)]
            env = {**os.environ, **(local_env() if owner_agent == "local" else {})}
            limits.run(cmd, tmp, env, rundir / "principal.log")
            answer = out.read_text(errors="replace").strip() if out.exists() else ""
        # an interview with no owner on the other end measures nothing: stop the run
        if not answer:
            raise RuntimeError(f"the owner's stand-in gave no answer to Q{asked + 1}; see principal.log")
        asked += 1
        per.append({"seconds": round(time.time() - t0), "undecided": bool(UNDECIDED.search(answer)),
                    "question_chars": len(question), "answer_chars": len(answer)})
        with open(log, "a") as f:
            f.write(f"## Q{asked}\n{question}\n\n**Owner:** {answer or '(no answer)'}\n\n")
    return asked, {"ended": ended, "cap": most, "undecided": sum(q["undecided"] for q in per), "per_question": per}


def run_specloop(task, taskdir, src, workdir, model, limits, rundir):
    """A spec, hidden intent tests, one build, then checks against the spec.

    A spec-writer turns the statement into numbered clauses. A test writer
    writes intent tests from the spec alone, before anything is built; they
    are moved out of the builder's reach, because a weak builder shown its
    checks treats them as the whole job. The builder builds from the spec and
    tests its own route. The harness then runs the intent tests and hands back
    the clauses they found unmet, never the tests. A reviewer compares the
    change with the spec both ways, missing and beyond it, and the builder
    gets one round on what the review found.

    `BENCH_STATEMENT=issue` writes the spec from the full statement; the
    default is the thin ask (title, problem, fixed names)."""
    import re as _re
    mode = os.environ.get("BENCH_STATEMENT", "ask")
    statement = "ISSUE.md" if mode == "issue" else "ASK.md"
    # the statement the spec is written from is the only one ever in the
    # checkout or its history: the builder cannot read past its spec
    prepare(task, taskdir, src, workdir, statement=statement)
    (workdir / "TASK.md").unlink(missing_ok=True)
    git("add", "-A", cwd=workdir)
    git("commit", "--quiet", "-m", "the statement alone", cwd=workdir)
    py = task["python"]
    env = {k: v for k, v in os.environ.items() if k not in ("PYTHONPATH", "PYTEST_PLUGINS")}
    phases, t = {}, time.time()

    def session(brief, log="sessions.log", role="implementer"):
        if limits.hit:
            return
        limits.run(role_cmd(limits, workdir, task, model, role, brief), workdir, env, rundir / log)

    # The size the planner cuts to is the builder's, read from the profile
    # table before anything runs: a builder nobody has sized is refused.
    builder = rolesmod.resolve(ROLES, "implementer", limits.agent, model)[1]
    profile, _ = profiles.lookup(builder)
    if profile is None:
        raise SystemExit(f"no profile matches the builder's model {builder!r}: add a row to {profiles.PATH}")
    hours = profile["work-package-hours"]

    def commit(message):
        git("add", "-A", cwd=workdir)
        git("commit", "--quiet", "--allow-empty", "-m", message, cwd=workdir)

    def keep_only(paths):
        """Undo every change a session made outside `paths`."""
        for line in git("status", "--porcelain", "--untracked-files=all", cwd=workdir).splitlines():
            rel = line[3:].split(" -> ")[-1]
            if any(rel == p or rel.startswith(p.rstrip("/") + "/") for p in paths):
                continue
            if line.startswith("??"):
                (workdir / rel).unlink(missing_ok=True)
            else:
                subprocess.run(["git", "checkout", "--quiet", "HEAD", "--", rel], cwd=workdir,
                               capture_output=True)

    # 0. an interview with the owner's stand-in, where asked for
    asked, interview_info = 0, None
    if mode == "interview":
        asked, interview_info = interview(task, taskdir, workdir, model, limits, rundir, session)
        keep_only(["INTERVIEW.md"])
        commit("the interview")
        phases["interview_seconds"] = round(time.time() - t); t = time.time()

    # 1. the spec
    session(SPEC_WRITER.format(statement=statement + (" with INTERVIEW.md, the owner's answers to questions about it,"
                                                       if asked else "")), role="spec-writer")
    keep_only(["SPEC.md"])
    spec = (workdir / "SPEC.md").read_text(errors="replace") if (workdir / "SPEC.md").exists() else ""
    clauses = dict(_re.findall(r"^\W*(S\d+)\W+(.+)$", spec, _re.M))
    commit("the spec")
    phases["spec_seconds"] = round(time.time() - t); t = time.time()

    # 1b. the plan: the spec's clauses cut into slices of the builder's size.
    # A script holds it to the rules a script can decide and a reviewer reads
    # it once for the one a script cannot; the planner gets one round on each.
    # What its round on the script's findings leaves goes up to the orchestrator.
    def read_plan():
        text = (workdir / "PLAN.md").read_text(errors="replace") if (workdir / "PLAN.md").exists() else ""
        parsed = slicesmod.parse(text)
        return parsed, slicesmod.problems(list(clauses), parsed)

    def replan(source, found):
        session(PLANNER_AGAIN.format(source=source, hours=hours, problems="\n".join(f"- {x}" for x in found)),
                role="planner")
        keep_only(["PLAN.md"])
        return read_plan()

    def settle(found):
        """One planner round on the script's findings, then the orchestrator."""
        plan, left = replan("A check of PLAN.md by script", found)
        if left and not limits.hit:
            plan_info["rulings"] += 1
            session(ORCHESTRATOR.format(
                question="The planner wrote PLAN.md, the order SPEC.md's clauses are built in. A check by script "
                         "found problems, and the planner's one round on them left these:\n"
                         + "\n".join(f"- {x}" for x in left) + "\n\n" + PLAN_RULES.format(hours=hours),
                act="Rewrite PLAN.md so it follows its rules. Change no clause of SPEC.md."), role="orchestrator")
            keep_only(["PLAN.md", "RULING.md"])
            if (workdir / "RULING.md").exists():
                with open(rundir / "RULINGS.md", "a") as f:
                    f.write((workdir / "RULING.md").read_text(errors="replace").strip() + "\n\n")
                (workdir / "RULING.md").unlink()
            plan, left = read_plan()
        return plan, left

    plan_info = {"builder": builder, "hours": hours, "rulings": 0}
    session(PLANNER.format(hours=hours), role="planner")
    keep_only(["PLAN.md"])
    plan, wrong = read_plan()
    plan_info["check_first"] = wrong
    if wrong:
        plan, wrong = settle(wrong)
    session(PLAN_REVIEWER, role="plan-reviewer")
    review_text = (workdir / "PLAN_REVIEW.md").read_text(errors="replace") if (workdir / "PLAN_REVIEW.md").exists() else ""
    keep_only(["PLAN.md"])
    (rundir / "PLAN_REVIEW.md").write_text(review_text)
    not_whole = [l for l in review_text.splitlines()
                 if _re.match(r"^[-*] ", l) and l[2:].strip().lower() not in ("none", "none.")]
    plan_info["review_items"] = len(not_whole)
    if not_whole:
        plan, wrong = replan("A reviewer who read PLAN.md against the code", [l[2:] for l in not_whole])
        if wrong:
            plan, wrong = settle(wrong)
    plan_info.update(check_last=wrong, slices=[len(ids) for _, ids, _ in plan["slices"]],
                     needs=sum(len(v) for v in plan["needs"].values()))
    commit("the plan")
    phases["plan_seconds"] = round(time.time() - t); t = time.time()

    # 2. intent tests, written now and then taken out of the builder's reach
    session(INTENT_WRITER.format(python=py), role="test-writer")
    keep_only(["tests/intent"])
    hidden = workdir.parent / f"{workdir.name}-intent"
    if (workdir / "tests" / "intent").exists():
        shutil.move(str(workdir / "tests" / "intent"), str(hidden))
    phases["intent_seconds"] = round(time.time() - t); t = time.time()

    def intent_check():
        """Each intent test's outcome on the work as it stands: id -> passed."""
        if not hidden.exists():
            return {}
        with tempfile.TemporaryDirectory() as tmp:
            tree = pathlib.Path(tmp) / "w"
            shutil.copytree(workdir, tree, symlinks=True, ignore=score_repo.SKIP)
            shutil.copytree(hidden, tree / "tests" / "intent")
            got, _ = score_repo.pytest(task, tree, ["tests/intent"])
        return got

    def unmet(got):
        ids = sorted({m.group(1) for tid, ok in got.items() if not ok
                      for m in [_re.search(r"test_(S\d+)", tid)] if m})
        return [f"- {c}: {clauses.get(c, '(clause not found in SPEC.md)')}" for c in ids]

    at_base = intent_check()

    # 3. the build
    session(BUILDER.format(python=py))
    commit("the build")
    phases["build_seconds"] = round(time.time() - t); t = time.time()

    # 4. the intent gate: the clauses unmet go back, never the tests
    after_build = intent_check()
    gaps = unmet(after_build)
    if gaps:
        session(BUILDER_AGAIN.format(python=py, problems="These clauses of SPEC.md are not met:\n" + "\n".join(gaps)))
    commit("after the intent gate")
    after_gate = intent_check()
    phases["gate_seconds"] = round(time.time() - t); t = time.time()

    # 5. the review, both ways, and one round on what it found
    session(REVIEWER, role="reviewer")
    keep_only_review = (workdir / "REVIEW.md").read_text(errors="replace") if (workdir / "REVIEW.md").exists() else ""
    keep_only([])   # a reviewer changes nothing
    (rundir / "REVIEW.md").write_text(keep_only_review)
    # a finding is a top-level bullet under one of the three headings; `none` is none
    found = [l for l in keep_only_review.splitlines()
             if _re.match(r"^[-*] ", l) and l[2:].strip().lower() not in ("none", "none.")]
    if found:
        session(BUILDER_AGAIN.format(python=py, problems="A review of the change against SPEC.md found:\n" + keep_only_review))
    after_review = intent_check()
    phases["review_seconds"] = round(time.time() - t)

    for name in ("SPEC.md", "PLAN.md", "ASK.md", "INTERVIEW.md"):
        if (workdir / name).exists():
            shutil.copy(workdir / name, rundir / name)
    if hidden.exists():
        shutil.copytree(hidden, rundir / "intent-tests")
    score = lambda g: f"{sum(g.values())}/{len(g)}"
    return {"work": workdir, "statement": statement if mode != "interview" else "ASK.md+interview",
            "questions": asked, "interview": interview_info, "phases": phases, "clauses": len(clauses),
            "plan": plan_info,
            "roles": {r: rolesmod.resolve(ROLES, r, limits.agent, model)[1] for r in rolesmod.SPECLOOP},
            "intent": {"at_base": score(at_base), "after_build": score(after_build),
                       "after_gate": score(after_gate), "after_review": score(after_review)},
            "gate_returned": gaps, "review_items": len(found)}


LEARNER = """You are the learner for one change to this repository. Your one job is to learn what the change needs and write it down in BRIEF.md for a colleague who will build it with no other notes. You write no code and change no file but BRIEF.md.

{statement} says what is wanted. Read the repository's agent guide and docs and the code the change touches.

You have a reading budget: about {cap} tokens of context in all. Spend it on what the builder cannot do without, and write BRIEF.md well before it runs out. When it does run out you will be stopped and asked for the brief at once.

BRIEF.md, about 6,000 tokens at most:
1. What the change is, in three sentences.
2. For each place the change touches: the file path and line range, and the code there QUOTED VERBATIM, then what to change in it. Quote the code; a description of code is no use to the builder.
3. New functions, classes and files to add, with their signatures, and the existing helpers to call (path, line, and the helper's code quoted).
4. How the repository's tests run, and the existing tests that touch this code (path and test names).
5. The order to build it in.
6. What you are unsure of.
Your turn ends when BRIEF.md is written."""

LEARNER_STOP = """Your reading budget is spent. Stop reading now. Write BRIEF.md from what you have learned, in the shape your instructions give, and end your turn."""

ACTOR = """You are the builder of one change to this repository. {statement} says what is wanted. BRIEF.md was written by a colleague who studied the repository for this change: the files, the functions, the helpers to reuse, how the tests run and the order to build in. Start from it, and read only what the brief does not tell you.

Build the change, add tests for it with the repository's other tests, keep the docs it makes stale up to date, and run the whole test suite with `{python} -m pytest -q` before you finish. Do not commit. Your turn ends when the change is built and the suite passes."""

# The guard: the brief is a colleague's reading, and it can be wrong. Before
# building, the builder holds it against the statement, which is the authority.
ACTOR_GUARD = """

Before you build, check the brief against {statement}. Go through {statement} one requirement at a time and find where the brief covers it. Where the brief leaves a requirement out, or says something {statement} does not (a different name, behaviour, case or rule), {statement} is right: read the code yourself for that part and build to {statement}. Write the requirements the brief missed or got wrong at the end of BRIEF.md under "Checked against {statement}" before you start building."""


def run_learnact(task, taskdir, src, workdir, model, limits, rundir):
    """Learn, then act: a learner with a capped reading budget writes BRIEF.md;
    a fresh builder gets the statement and the brief and nothing of the
    learner's context.

    The cap is a share of the model's window (BENCH_LEARN_SHARE, default a
    third). The harness watches the learner's session and, once its context
    passes the cap, stops it and resumes the same session with one order:
    write the brief now. So the reading is bounded the way time is for a
    person told how long they have, and the builder starts clean."""
    statement = "ASK.md" if os.environ.get("BENCH_STATEMENT") == "ask" else "ISSUE.md"
    prepare(task, taskdir, src, workdir, statement=statement)
    (workdir / "TASK.md").unlink(missing_ok=True)
    git("add", "-A", cwd=workdir); git("commit", "--quiet", "-m", "the statement alone", cwd=workdir)
    env = {k: v for k, v in os.environ.items() if k not in ("PYTHONPATH", "PYTEST_PLUGINS")}
    window = int(os.environ.get("BENCH_PI_CONTEXT", "60000"))
    cap = int(window * float(os.environ.get("BENCH_LEARN_SHARE", "0.33")))
    sessions = workdir.parent / f"{workdir.name}-pi" / "sessions"
    phases, t = {}, time.time()

    def context_now(since):
        """The newest learner session's context, from its last assistant turn."""
        files = sorted(p for p in sessions.glob("*.jsonl") if p.stat().st_mtime >= since) if sessions.exists() else []
        if not files:
            return 0
        ctx = 0
        for line in open(files[-1], errors="replace"):
            try:
                m = (json.loads(line).get("message") or {})
            except ValueError:
                continue
            if m.get("role") == "assistant":
                u = m.get("usage") or {}
                ctx = u.get("input", 0) + u.get("cacheRead", 0) + u.get("output", 0)
        return ctx

    # 1. learn, watched against the cap
    started = time.time()
    cmd = agent_cmd(limits, workdir, task, model, LEARNER.format(statement=statement, cap=cap))
    stopped = False
    with open(rundir / "sessions.log", "a") as out:
        proc = subprocess.Popen(cmd, cwd=workdir, env=env, stdout=out, stderr=subprocess.STDOUT,
                                start_new_session=True)
        while proc.poll() is None:
            time.sleep(10)
            if limits.check():
                break
            if context_now(started) > cap:
                stopped = True
                break
        if proc.poll() is None:
            os.killpg(proc.pid, signal.SIGTERM)
            try:
                proc.wait(30)
            except subprocess.TimeoutExpired:
                os.killpg(proc.pid, signal.SIGKILL)
    if stopped or not (workdir / "BRIEF.md").exists():
        # the same session, resumed with one order: write the brief now
        limits.run(agent_cmd(limits, workdir, task, model, LEARNER_STOP), workdir,
                   {**env, "PI_EXTRA_ARGS": "--continue"}, rundir / "sessions.log")
    brief = (workdir / "BRIEF.md").read_text(errors="replace") if (workdir / "BRIEF.md").exists() else ""
    (rundir / "BRIEF.md").write_text(brief)
    # only the brief survives the learner
    for line in git("status", "--porcelain", "--untracked-files=all", cwd=workdir).splitlines():
        rel = line[3:].split(" -> ")[-1]
        if rel == "BRIEF.md":
            continue
        if line.startswith("??"):
            (workdir / rel).unlink(missing_ok=True)
        else:
            subprocess.run(["git", "checkout", "--quiet", "HEAD", "--", rel], cwd=workdir, capture_output=True)
    git("add", "-A", cwd=workdir); git("commit", "--quiet", "--allow-empty", "-m", "the brief", cwd=workdir)
    phases["learn_seconds"] = round(time.time() - t); t = time.time()

    # 2. act, in a fresh session
    guard = os.environ.get("BENCH_LEARN_GUARD") == "1"
    order = ACTOR + (ACTOR_GUARD if guard else "")
    session_cmd = agent_cmd(limits, workdir, task, model, order.format(statement=statement, python=task["python"]))
    limits.run(session_cmd, workdir, env, rundir / "sessions.log")
    phases["act_seconds"] = round(time.time() - t)
    if guard and (workdir / "BRIEF.md").exists():
        (rundir / "BRIEF.checked.md").write_text((workdir / "BRIEF.md").read_text(errors="replace"))
    return {"work": workdir, "statement": statement, "phases": phases, "learn_cap": cap, "guard": guard,
            "learn_stopped_at_cap": stopped, "brief_lines": len(brief.splitlines())}


def clear_workdirs(workdir):
    """Remove a recorded run's working directories under --work (the checkout,
    its Pi state, an engine copy): /tmp is a RAM disk with a per-user quota, and
    408 of them left behind filled it and failed later runs (2026-12-07). The
    record already holds the work, the sessions and the scores. Engine copies
    are read-only, so each entry is made writable before it goes."""
    def writable(func, path, _exc):
        os.chmod(path, 0o700); func(path)
    for d in workdir.parent.glob(f"{workdir.name}*"):
        if d.name != workdir.name and not d.name.startswith(workdir.name + "-"):
            continue
        if d.is_dir() and not d.is_symlink():
            for sub in d.rglob("*"):
                if sub.is_dir() and not sub.is_symlink():
                    try:
                        os.chmod(sub, 0o700)
                    except OSError:
                        pass
            try:
                shutil.rmtree(d, onexc=writable)
            except OSError as e:
                # a root-owned leftover (a container's mount point) stays; the record must not fail over it
                print(f"could not clear {d}: {e}", file=sys.stderr)


ARMS = {"plain": run_plain, "engine": run_engine, "staged": run_staged, "tdd": run_tdd,
        "specloop": run_specloop, "learnact": run_learnact}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--task", required=True)
    ap.add_argument("--arm", required=True, choices=sorted(ARMS))
    ap.add_argument("--tier", default="light")
    ap.add_argument("--agent", default="claude", choices=["claude", "codex", "local", "pi"],
                    help="the harness every session runs in")
    ap.add_argument("--model", help="model id for every session; default is the palette's tier "
                                    "for claude and gpt-6-luna for codex")
    ap.add_argument("--budget-usd", type=float, default=6.0)
    ap.add_argument("--timeout", type=int, default=5400, help="seconds of wall time for the arm")
    ap.add_argument("--out", required=True, help="durable directory for run records")
    ap.add_argument("--cache", required=True, help="where task sources are cloned")
    ap.add_argument("--work", default="/tmp", help="parent of the agent's working directory")
    ap.add_argument("--rescore", help="re-grade an existing run id without running the model")
    ap.add_argument("--roles", help="a role table: [models] tier -> model id and [roles] role -> tier or "
                                    "model id, as in constellation.toml; a role it lists runs on that "
                                    "model, the rest on --model")
    ap.add_argument("--local", action="store_true",
                    help="with --agent codex: serve --model from this machine's llama.cpp server")
    a = ap.parse_args()

    taskdir = task_dir(a.task)
    task = tomllib.load(open(taskdir / "task.toml", "rb"))
    src = fetch(task, a.cache)
    out = pathlib.Path(a.out)

    if a.rescore:
        rundir = out / a.rescore
        rec = json.load(open(rundir / "record.json"))
    else:
        started = datetime.datetime.now().astimezone()
        model = a.model or {"codex": "gpt-6-luna", "local": "qwen-27b", "pi": "qwen-27b-medium"}.get(a.agent) or harness.tier_model(a.tier)
        if a.agent == "local" or a.local:
            import socket
            with socket.socket() as sock:
                sock.bind(("127.0.0.1", 0)); port = sock.getsockname()[1]
            # a model label ending -medium or -low asks the proxy for that reasoning
            # effort with the card's sampling; the plain name is the untuned default
            effort = next((e for e in ("medium", "low") if model.endswith("-" + e)), "")
            proxy = subprocess.Popen([sys.executable, "-m", "bench.local_proxy", str(port),
                                      os.environ.get("BENCH_LOCAL_UPSTREAM", "http://localhost:8005"),
                                      effort], cwd=ROOT,
                                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            LOCAL["url"] = f"http://127.0.0.1:{port}"
            import atexit
            atexit.register(proxy.terminate)
            time.sleep(1)
        label = a.tier if a.agent == "claude" and not a.model else model.replace(".", "")
        # steering a Pi run between learning and acting goes through the proxy,
        # and the run's name says which controls were on
        steer = {k[len("BENCH_STEER_"):].lower(): v for k, v in os.environ.items()
                 if k.startswith("BENCH_STEER_") and k != "BENCH_STEER_WINDOW" and v}
        if steer and a.agent == "pi":
            label += "-steer-" + "-".join(f"{k}{'' if v == '1' else v}" for k, v in sorted(steer.items()))
            import socket, atexit
            with socket.socket() as sock:
                sock.bind(("127.0.0.1", 0)); sport = sock.getsockname()[1]
            upstream = os.environ.get("BENCH_PI_BASE", "http://localhost:8005/v1").removesuffix("/v1")
            sproxy = subprocess.Popen([sys.executable, "-m", "bench.local_proxy", str(sport), upstream, ""],
                                      cwd=ROOT, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                      env={**os.environ, "BENCH_PROXY_MODEL": "",
                                           "BENCH_STEER_WINDOW": os.environ.get("BENCH_PI_CONTEXT", "60000")})
            atexit.register(sproxy.terminate)
            os.environ["BENCH_PI_BASE"] = f"http://127.0.0.1:{sport}/v1"
            time.sleep(1)
        if a.arm == "learnact" and os.environ.get("BENCH_LEARN_GUARD") == "1":
            label += "-guard"
        run_id = f"{a.task}-{a.arm}-{label}-{started:%Y%m%dT%H%M%S}-{os.getpid() % 1000:03d}"
        rundir = out / run_id
        rundir.mkdir(parents=True)
        workdir = pathlib.Path(a.work) / f"bench-{run_id}"
        limits = Limits(workdir, a.budget_usd, a.timeout, a.agent, started)
        ROLES.update(rolesmod.load(a.roles))
        got = ARMS[a.arm](task, taskdir, src, workdir, model, limits, rundir)
        wall = (datetime.datetime.now().astimezone() - started).total_seconds()
        shutil.copytree(got.pop("work"), rundir / "work", symlinks=True,
                        ignore=shutil.ignore_patterns("__pycache__", ".git", ".worktrees"))
        if (workdir / ".agent-work").exists():
            shutil.copytree(workdir / ".agent-work", rundir / "agent-work-root", symlinks=True)
        # a run whose roles sit on different models leaves sessions in more
        # than one harness; each keeps its transcripts in its own place
        logs = []
        if "pi" in limits.agents:
            # the record keeps its own copy of the Pi sessions: the working
            # directory beside them is removed once the run is recorded
            pisess = workdir.parent / f"{workdir.name}-pi" / "sessions"
            if pisess.exists():
                shutil.copytree(pisess, rundir / "pi-sessions")
            logs += sorted(str(p) for p in (rundir / "pi-sessions").glob("**/*.jsonl"))
        if "codex" in limits.agents:
            logs += measure.codex_transcripts(workdir, started)
        if limits.agents - {"pi", "codex"}:
            logs += measure.transcripts(workdir)
        (rundir / "transcripts.txt").write_text("\n".join(logs) + "\n")
        # every session of an engine run should have used the run's own engine copy
        foreign = sum(1 for p in logs if str(INSTALLED_ENGINE) in open(p, errors="replace").read()
                      ) if a.arm == "engine" and a.agent == "claude" else None
        rec = {"run_id": run_id, "task": a.task, "task_commit": task.get("commit"),
               "arm": a.arm, "tier": a.tier, "agent": a.agent, "model": model,
               "engine_commit": git("rev-parse", "--short", "HEAD", cwd=ROOT),
               "engine_dirty": bool(git("status", "--short", "--", "engine", "assemblies", "skills", "spine", cwd=ROOT)),
               "started": started.isoformat(timespec="seconds"),
               "wall_seconds": round(wall), "limit_hit": limits.hit,
               "budget_usd": a.budget_usd, "timeout_seconds": a.timeout, **got,
               "sessions_on_installed_engine": foreign,
               "usage_waited_seconds": getattr(limits, "waited", 0),
               "steer": {k: v for k, v in os.environ.items() if k.startswith("BENCH_STEER_")},
               **measure.summarise(workdir, task.get("leak-patterns", []), sorted(limits.agents), started)}
        if "pi" in limits.agents:
            clear_workdirs(workdir)

    if a.agent == "pi" and not rec.get("tool_calls_total"):
        # a model that never made a call did not attempt the task (every request
        # refused: Qwen4 and an effort its template lacks, 2026-12-09); the run is
        # kept for its logs but is no result, and it fails so the round redoes it
        json.dump(rec, open(rundir / "record.json", "w"), indent=1)
        print(f"no tool calls: {run_id} is not a result; see {rundir}/sessions.log", file=sys.stderr)
        sys.exit(3)
    if task.get("kind") == "repo":
        rec["repo_score"] = score_repo.score(task, taskdir, rundir / "work")
        rec["task_commit"] = task["base"]
        rec["trace"] = {**tracemod.trace(rundir / "work"), "map": tracemod.map_report(rundir / "work", ROOT)}
        json.dump(rec, open(rundir / "record.json", "w"), indent=1)
        brief = {k: rec.get(k) for k in (
            "run_id", "task", "arm", "agent", "model", "engine_commit", "started", "wall_seconds",
            "limit_hit", "engine_end", "sessions", "cost_usd", "tool_calls_total", "statement")}
        sc = rec["repo_score"]
        brief.update(targets_passing=sc["targets_passing"], targets_total=sc["targets_total"],
                     regressions=sc["regressions"])
        with open(out / "INDEX.jsonl", "a") as f:
            f.write(json.dumps({**brief, "rescored": bool(a.rescore)}) + "\n")
        print(json.dumps({**brief, "by_role": rec.get("by_role")}, indent=1))
        return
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
