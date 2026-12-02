"""Run the planner's job alone, several ways, and score the cases it writes.

    python3 -m bench.planner --variant whole|per-step|units [--model M] --out DIR --cache DIR --runs DIR

The question this answers: can a weak model, led through the source by a
procedure, write cases as good as a stronger model reading it whole? Each
variant is a procedure for the same job -- say what shows each step is done --
and each is scored the same way (`bench.cases_mal`), with no code built.

  whole     one session reads the guide and writes every step's cases.
  per-step  one session a step, handed only that step's section.
  units     the section is cut into numbered units by this script, and the
            session must answer for every unit: cases that cite it, or `none`.
            A unit left unanswered is found by this script, not by a model,
            and goes back once.
"""
import argparse, datetime, json, os, pathlib, re, shutil, tomllib
from concurrent.futures import ThreadPoolExecutor

from bench import cases_mal, cover_mal, measure
from bench import run as benchrun

HERE = pathlib.Path(__file__).resolve().parent

FORMAT = """Each line of a cases file is one case: what a person types at that step's prompt, then ` => `, then what the REPL prints back for it. The lines of one file are typed in order into one fresh session of that step, so a definition a person typed on one line is there for the lines after it. The expected part is only the REPL's answer to that line: never the `user> ` prompt, and never an echo of what was typed. A cases file holds only what a person types: where the guide has the interpreter itself define something when it starts, the cases use it and never type its definition. Where the printed text cannot be known exactly (an error message, how a function prints), write the expected part as a regular expression between slashes: `(abc 1 2) => /abc.*not found/`. Where a line prints several lines, join them with a literal \\n."""

COMPLETE = """Give every behaviour the guide states for the step a case, using its own examples where it has them, and the edges it names (nil, empty, the error) as cases of their own. A behaviour the guide lets a builder put off still gets a case in the first step whose own required behaviour stands on it. Where the guide gives no example, write the case yourself. This is the list each step is built and checked against: a sample of it is not the list, and a line no one could type is not a case."""

WHOLE = """You are the planner. Your one job is to say, for each step of this task, what shows it is done. You write no code and no tests.

Read TASK.md and guide.md in this directory. For each of the eleven steps TASK.md names, write the file cases/<step name>.txt (for example cases/step4_if_fn_do.txt).

""" + FORMAT + """

Take the cases from guide.md: go through its text for the step, section by section. """ + COMPLETE + """

Your turn ends when all eleven files exist. Reply with the number of cases in each."""

PER_STEP = """You are the planner for one step of this task: {stage}. Your one job is to say what shows this step is done. You write no code and no tests.

Read TASK.md, then guide/{stage}.md, which is the guide's whole section for this step (guide/intro.md has the guide's general notes, should you need them). Write the file cases/{stage}.txt.

""" + FORMAT + """

Take the cases from guide/{stage}.md, top to bottom. """ + COMPLETE + """

Your turn ends when cases/{stage}.txt exists. Reply with the number of cases in it."""

UNITS = """You are the planner for one step of this task: {stage}. Your one job is to say what shows this step is done. You write no code and no tests.

Read TASK.md. The guide's section for this step has been cut into numbered units in units/{stage}.txt: each unit is one paragraph, list item or code block, headed by its number (U01, U02, ...) and its lines in guide.md. Write the file cases/{stage}.txt by answering for every unit, in order, with one of:

- one or more cases that show the behaviour the unit states, each ending with ` ; ` and the unit's number, like `(count nil) => 0 ; U14`;
- or, where the unit states nothing a person could see at this step's prompt (advice on how to build, a pointer elsewhere, something only a later step can show), one line `# U14 none: <why, in a few words>`.

Every unit number must appear in the file, as a case or as a `none` line.

""" + FORMAT + """

For a unit that states behaviour: use the guide's own example where the unit has one, and give each edge it names (nil, empty, the error) a case of its own. A behaviour the guide lets a builder put off still gets its cases here when this step's own required behaviour stands on it.

Your turn ends when cases/{stage}.txt answers every unit."""

# The same job from a different seat. Each is added to the units brief, so the
# procedure (answer every unit) is unchanged and only what the planner looks
# for in a unit differs. Opinions from different seats are then merged.
VIEWS = {
    "spec": "",
    "mistakes": """Read each unit as someone who will use this step and get things wrong. Beside the case that shows the unit working, write the cases a careless or curious person would type against it: the empty form, nil where a value belongs, an empty list, too few or too many arguments, a name never defined, the same thing nested inside itself. Write a case only where the units tell you what must come back; where they do not, leave it out.""",
    "printing": """Read each unit for what the person sees. For every kind of value this step can produce (numbers, nil, true and false, symbols, strings with spaces, quotes, backslashes and newlines in them, empty and nested lists, functions, and whatever else this step adds), write cases that pin down exactly how it is printed back, and how printing with and without quoting differ where the step has both. Write a case only where the units tell you the printed form.""",
    "downstream": """Read each unit asking what the steps after this one will lean on. The other steps' units are in units/ beside this one: look through the later ones for anything they use that this step introduces (a function, a kind of value, a way something is printed, a definition made when the interpreter starts), and make sure each such thing has cases here, including under headings that say it may be put off.""",
}

UNITS_AGAIN = """You are the planner for one step of this task: {stage}. An earlier session wrote cases/{stage}.txt from the numbered units in units/{stage}.txt, and left these units unanswered: {missing}.

Read TASK.md, the units named above in units/{stage}.txt, and the cases file as it stands. For each missing unit add, at the place in the file its behaviour belongs, either cases ending with ` ; <unit number>` or one line `# <unit number> none: <why>`. Change nothing else.

""" + FORMAT + """

Your turn ends when every unit named above appears in cases/{stage}.txt."""

EDGES = """You are the planner for one step of this task: {stage}. An earlier session wrote cases/{stage}.txt from the numbered units in units/{stage}.txt; each case ends with the number of the unit it came from. Your one job now is to add the edge cases that list does not yet have. You write no code and no tests, and you change no line that is already there.

Read TASK.md, units/{stage}.txt and cases/{stage}.txt. Go through the units that have cases, in order. For each behaviour such a unit states, ask each of these in turn, and where the answer is a case the file lacks, add it after that unit's existing cases, ending with ` ; ` and the unit's number:

1. Nothing given: the form or function with no arguments, or an empty line.
2. nil, false and true where a value is expected.
3. An empty list (and an empty string, vector or hash-map once this step has them).
4. Nested: the same thing inside another form, or with a form as its argument.
5. More: several arguments, a long list, a deep nesting.
6. The wrong kind of value, or a name that is not defined: the error, as a pattern.
7. Twice in a row: something defined or changed on one line and used on the next.

An edge that does not apply to a behaviour is skipped without a line. Use what the units say the result is; where they do not say, leave the edge out and do not guess.

""" + FORMAT + """

Your turn ends when you have been through every unit that has cases. Reply with the number of cases you added."""

STEP_HEAD = re.compile(r"^### Step ([0-9A]):", re.M)


def sections(guide, stages):
    """The guide's text per step, cut at its own `### Step N:` headings, as
    (first line number, text); plus everything before step 0 as `intro`."""
    lines = guide.splitlines()
    marks = [(i, STEP_HEAD.match(l).group(1)) for i, l in enumerate(lines) if STEP_HEAD.match(l)]
    end = next((i for i, l in enumerate(lines) if l.startswith("### Next Steps")), len(lines))
    out = {"intro": (1, "\n".join(lines[:marks[0][0]]))}
    for (i, key), nxt in zip(marks, [m[0] for m in marks[1:]] + [end]):
        stage = next(s for s in stages if s.startswith(f"step{key}_"))
        out[stage] = (i + 1, "\n".join(lines[i:nxt]))
    return out


def units(first_line, text):
    """Cut a section into units: a paragraph, one list item with its
    continuation lines, or one fenced code block. Mechanical on purpose: the
    list a planner must answer is made by a script, so nothing is skipped
    because a reader's attention moved on."""
    out, cur, start, fenced = [], [], None, False
    def flush():
        nonlocal cur, start
        if any(l.strip() for l in cur):
            out.append((start, start + len(cur) - 1, "\n".join(cur).rstrip()))
        cur, start = [], None
    for n, line in enumerate(text.splitlines(), first_line):
        fence = line.strip().startswith("```")
        item = bool(re.match(r"\s*([*-]|\d+\.)\s+", line))
        if not fenced and (not line.strip() or item or fence or line.startswith("#")):
            flush()
        if fence:
            fenced = not fenced
        if line.strip() or fenced:
            if start is None:
                start = n
            cur.append(line)
        if fence and not fenced:
            flush()
    flush()
    return out


PUT_OFF = re.compile(r"#{3,5}\s*(Deferrable|Optional)")
NAME = re.compile(r"[a-z*!?<>=+\-/][a-z0-9*!?<>=+\-/]*")


def put_off_lines(first_line, text):
    """The guide.md line numbers of a section that sit under a heading saying
    a builder may put the work off."""
    out, off = set(), False
    for n, line in enumerate(text.splitlines(), first_line):
        if PUT_OFF.match(line):
            off = True
        elif re.match(r"#{2,3}\s", line) and not line.startswith("####"):
            off = False
        if off:
            out.add(n)
    return out


def stood_on(secs, stages):
    """What a script can read off the guide about one part standing on
    another: a name first introduced where a builder may put the work off,
    and then called -- `(name ...)` -- in a later step's required text.
    `{stage: {name: [steps that use it]}}`. No model is asked; this is the
    judgement "this belongs here because a later part needs it", computed."""
    off = {s: put_off_lines(*secs[s]) for s in stages}
    part = {}
    for s in stages:
        first, text = secs[s]
        lines = list(enumerate(text.splitlines(), first))
        part[s] = ("\n".join(l for n, l in lines if n not in off[s]),
                   "\n".join(l for n, l in lines if n in off[s]))
    seen, out = set(), {s: {} for s in stages}
    for i, s in enumerate(stages):
        for name in re.findall(r"`([^`\s]+)`", part[s][1]):
            if name in seen or len(name) < 2 or not NAME.fullmatch(name):
                continue
            seen.add(name)
            call = re.compile(r"\(\s*" + re.escape(name) + r"[\s)]")
            users = [u for u in stages[i + 1:] if call.search(part[u][0])]
            if users:
                out[s][name] = users
    return out, off


def write_cases(workdir, session, stages, variant, workers=3, view="spec"):
    """Carry out one planner procedure in `workdir` (which holds guide.md), through
    `session(brief, log)`; leaves cases/<step>.txt and, for the unit procedures,
    units/<step>.txt. Returns what the unit bookkeeping found."""
    (workdir / "cases").mkdir()
    secs = sections((workdir / "guide.md").read_text(), stages)
    unanswered = {}
    if variant == "whole":
        session(WHOLE, "session-planner.log")
    else:
        (workdir / "guide").mkdir()
        (workdir / "guide" / "intro.md").write_text(secs["intro"][1] + "\n")
        (workdir / "units").mkdir()
        cut = {}
        needs, off = stood_on(secs, stages)
        deps = variant == "units-deps"
        for s in stages:
            first, text = secs[s]
            (workdir / "guide" / f"{s}.md").write_text(text + "\n")
            cut[s] = units(first, text)
            def head(i, lo, hi, body):
                note = ""
                if deps and lo in off[s]:
                    used = sorted({f"`{n}` is used by {', '.join(u)}" for n, u in needs[s].items()
                                   if re.search(r"`" + re.escape(n) + r"`", body)})
                    note = (" -- may be put off, BUT REQUIRED HERE: " + "; ".join(used)) if used \
                        else " -- may be put off"
                return f"U{i:02d} [guide.md lines {lo}-{hi}]{note}\n{body}\n\n"
            (workdir / "units" / f"{s}.txt").write_text(
                "".join(head(i, lo, hi, body) for i, (lo, hi, body) in enumerate(cut[s], 1)))
        if variant == "per-step":
            shutil.rmtree(workdir / "units")
            (workdir / "guide.md").unlink()
        else:
            shutil.rmtree(workdir / "guide")
            (workdir / "guide.md").unlink()
        brief = PER_STEP if variant == "per-step" else UNITS
        if variant == "units-deps":
            brief = UNITS.replace("Every unit number must appear in the file, as a case or as a `none` line.",
                "Every unit number must appear in the file, as a case or as a `none` line. Some unit headings "
                "say `may be put off`: the guide lets a builder leave that behaviour for later. Where such a "
                "heading goes on to say `BUT REQUIRED HERE`, a later step is built on that behaviour, so it "
                "counts in this step and its unit gets cases, never `none`. A unit that only says `may be put "
                "off` still gets cases where you can write them.")
        if VIEWS.get(view):
            brief = brief.replace("Every unit number must appear in the file",
                                  VIEWS[view] + "\n\nEvery unit number must appear in the file", 1)
        with_units = variant in ("units", "units-edges", "units-deps")
        with ThreadPoolExecutor(max_workers=workers) as pool:
            list(pool.map(lambda s: session(brief.format(stage=s), f"session-{s}.log"), stages))
        if with_units:
            def missing(s):
                p = workdir / "cases" / f"{s}.txt"
                seen = set(re.findall(r"\bU(\d\d)\b", p.read_text())) if p.exists() else set()
                return [f"U{i:02d}" for i in range(1, len(cut[s]) + 1) if f"{i:02d}" not in seen]
            unanswered = {s: missing(s) for s in stages}
            again = [s for s in stages if unanswered[s]]
            with ThreadPoolExecutor(max_workers=workers) as pool:
                list(pool.map(lambda s: session(UNITS_AGAIN.format(stage=s, missing=", ".join(unanswered[s])),
                                                f"session-again-{s}.log"), again))
            before = {s: len(cases_mal.parse((workdir / "cases" / f"{s}.txt").read_text()))
                      if (workdir / "cases" / f"{s}.txt").exists() else 0 for s in stages}
            if variant == "units-edges":
                with ThreadPoolExecutor(max_workers=workers) as pool:
                    list(pool.map(lambda s: session(EDGES.format(stage=s), f"session-edges-{s}.log"), stages))
            unanswered = {"cases_before_edges": before,
                          "first_pass": {s: len(v) for s, v in unanswered.items()},
                          "after_second": {s: len(missing(s)) for s in stages},
                          "units": {s: len(cut[s]) for s in stages}}

    return unanswered


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--variant", required=True, choices=["whole", "per-step", "units", "units-edges", "units-deps"])
    ap.add_argument("--agent", default="codex", choices=["claude", "codex"])
    ap.add_argument("--model", default="gpt-6-luna")
    ap.add_argument("--view", default="spec", choices=sorted(VIEWS), help="the seat the planner reads each unit from")
    ap.add_argument("--budget-usd", type=float, default=2.0)
    ap.add_argument("--timeout", type=int, default=3600)
    ap.add_argument("--out", required=True)
    ap.add_argument("--cache", required=True)
    ap.add_argument("--runs", required=True, help="bench run records: the implementations cases are tried on")
    ap.add_argument("--work", default="/tmp")
    a = ap.parse_args()

    taskdir = HERE / "tasks" / "mal"
    task = tomllib.load(open(taskdir / "task.toml", "rb"))
    src = benchrun.fetch(task, a.cache)
    stages = task["stages"]
    started = datetime.datetime.now().astimezone()
    run_id = (f"planner-{a.variant}{'' if a.view == 'spec' else '-' + a.view}-{a.model.replace('.', '')}"
              f"-{started:%Y%m%dT%H%M%S}-{os.getpid() % 1000:03d}")
    rundir = pathlib.Path(a.out) / run_id
    rundir.mkdir(parents=True)
    workdir = pathlib.Path(a.work) / f"bench-{run_id}"
    benchrun.prepare(task, taskdir, src, workdir)
    limits = benchrun.Limits(workdir, a.budget_usd, a.timeout, a.agent, started)
    env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}

    def session(brief, log):
        if limits.hit:
            return
        cmd = ([benchrun.codex_wrapper(workdir, nested=False), a.model, brief] if a.agent == "codex" else
               ["claude", "-p", brief, "--model", a.model, *benchrun.TOOLS, "--append-system-prompt",
                benchrun.harness.HEADLESS, "--setting-sources", "project", "--strict-mcp-config"])
        limits.run(cmd, workdir, env, rundir / log)

    unanswered = write_cases(workdir, session, stages, a.variant, int(os.environ.get("WS_JOB_CORES", "3")), a.view)

    wall = (datetime.datetime.now().astimezone() - started).total_seconds()
    shutil.copytree(workdir / "cases", rundir / "work" / "cases")
    if (workdir / "units").exists():
        shutil.copytree(workdir / "units", rundir / "work" / "units")
    rec = {"run_id": run_id, "variant": a.variant, "view": a.view, "agent": a.agent, "model": a.model,
           "started": started.isoformat(timespec="seconds"), "wall_seconds": round(wall),
           "limit_hit": limits.hit, "unanswered_units": unanswered,
           **{k: v for k, v in measure.summarise(workdir, [], a.agent, started).items()
              if k in ("sessions", "tokens", "cost_usd", "tool_calls_total")},
           "score": cases_mal.evaluate(rundir / "work" / "cases", src, stages, a.runs),
           "cover": {k: v for k, v in cover_mal.cover(rundir, src, stages).items() if k != "by_stage"}}
    json.dump(rec, open(rundir / "record.json", "w"), indent=1)
    sc = rec["score"]
    brief = {"run_id": run_id, "variant": a.variant, "model": a.model, "sessions": rec["sessions"],
             "tokens_total": sum(rec["tokens"].values()), "cost_usd": rec["cost_usd"],
             "wall_seconds": rec["wall_seconds"], "cases": sc["cases"], "right": sc["right"],
             "caught": f"{sc['caught']}/{sc['defective']}",
             "caught_required": f"{sc['caught_required']}/{sc['defective_required']}",
             "cried_wolf": f"{sc['wolf']}/{sc['sound']}",
             "behaviours_named": f"{rec['cover']['named']}/{rec['cover']['behaviours']}"}
    with open(pathlib.Path(a.out) / "INDEX.jsonl", "a") as f:
        f.write(json.dumps(brief) + "\n")
    print(json.dumps(brief, indent=1))


if __name__ == "__main__":
    main()
