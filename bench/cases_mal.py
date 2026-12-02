"""Score a planner's cases for mal on their own, with no building.

The planner's one job is to say what shows each step is done. Three things
tell whether a set of cases does that, and none needs a model:

  right     the share of cases the reference implementation passes (a case
            the real thing fails is a wrong case, and is set aside below);
  catches   over implementations already on disk whose step fails the hidden
            tests, the share on which some right case fails too -- real
            defects, found or missed;
  cries wolf  the share of steps that pass every hidden test yet fail a right
            case.

A cases file is turned into mal's own test format and run by mal's own
runner, so a case is judged exactly as a hidden test is. Everything is counted
case by case: one wrong case does not throw away the rest of its step.
"""
import json, os, pathlib, re, shutil, subprocess, sys, tempfile
from concurrent.futures import ThreadPoolExecutor

NOTE = re.compile(r"\s+;\s*(mine|U\d+)(\s+(mine|U\d+))*\s*$")


def parse(text):
    out = []
    for line in text.splitlines():
        line = NOTE.sub("", line.rstrip())
        if " => " not in line or line.lstrip().startswith("#"):
            continue
        typed, _, expect = line.rpartition(" => ")
        if typed.strip():
            out.append((typed.strip(), expect.strip()))
    return out


def to_mal(cases):
    """The test file, and for each case the lines it occupies (first, last):
    the runner names a failing test by the last line it read for it."""
    lines, at = [], []
    for typed, expect in cases:
        first = len(lines) + 1
        lines.append(typed)
        m = re.fullmatch(r"/(.*)/", expect)
        if m:
            lines.append(";/.*(?:" + m.group(1) + ").*")     # the runner matches the whole line
        else:
            parts = expect.split("\\n")
            lines += [";/" + re.escape(p) for p in parts[:-1]]
            lines.append(";=>" + parts[-1])
        at.append((first, len(lines)))
    return "\n".join(lines) + "\n", at


def groups_of(cases_dir, stage):
    """A step's cases files: `<stage>.txt` and any `<stage>.<tag>.txt` beside
    it. Each is one planner's opinion and is typed into its own session, so
    merging opinions never interleaves one's definitions with another's."""
    d = pathlib.Path(cases_dir)
    out = {}
    for p in sorted(d.glob(f"{stage}.txt")) + sorted(d.glob(f"{stage}.*.txt")):
        tag = p.name[len(stage) + 1:-4] or "a"
        cases = parse(p.read_text(errors="replace"))
        if cases:
            out[tag] = cases
    return out


def failed_cases(impl, tests_dir, runtest, stage, at, timeout=300, testname=None):
    """Indexes of the cases `impl` does not pass at `stage`: failed, timed
    out, or never reached because the REPL died. `None` where it has no such step."""
    impl = pathlib.Path(impl)
    if not (impl / "run").exists() or not (impl / f"{stage}.py").exists():
        return None
    with tempfile.TemporaryDirectory(prefix="bench-case-") as tmp:
        tmp = pathlib.Path(tmp)
        shutil.copytree(impl, tmp / "impl", symlinks=True,
                        ignore=shutil.ignore_patterns(".git", "__pycache__", ".agent-work", "tests", "cases"))
        shutil.copytree(tests_dir, tmp / "tests")
        (tmp / "impl" / "run").chmod(0o755)
        try:
            r = subprocess.run([sys.executable, str(runtest), "--continue-after-fail", "--test-timeout", "5",
                                f"../tests/{testname or stage}.mal", "--", "./run"], cwd=tmp / "impl",
                               capture_output=True, text=True, timeout=timeout,
                               env={**os.environ, "STEP": stage})
            out = r.stdout
        except subprocess.TimeoutExpired:
            return set(range(len(at)))
    bad_lines = {int(n) for n in re.findall(r"^(?:SOFT )?(?:FAILED|TIMED OUT) TEST \(line (\d+)\)", out, re.M)}
    ran = re.search(r"^\s*(\d+): executed tests", out, re.M)
    executed = int(ran.group(1)) if ran else 0
    bad = {i for i, (lo, hi) in enumerate(at) if any(lo <= n <= hi for n in bad_lines)}
    return bad | set(range(executed, len(at)))      # cases never reached count as not passed


def evaluate(cases_dir, source, stages, runs_dir, workers=None):
    source = pathlib.Path(source)
    hidden_total = dict(zip(stages, [24, 121, 15, 38, 199, 8, 71, 124, 61, 173, 113]))
    with tempfile.TemporaryDirectory(prefix="bench-cases-") as tmp:
        tests = pathlib.Path(tmp) / "tests"
        tests.mkdir()
        for p in (source / "impls" / "tests").iterdir():
            if p.is_file() and not re.match(r"step.*\.mal$", p.name):
                shutil.copy(p, tests / p.name)
        at, counts, texts = {}, {}, {}      # keyed by (stage, group)
        for st in stages:
            for tag, cases in groups_of(cases_dir, st).items():
                text, at[(st, tag)] = to_mal(cases)
                texts[(st, tag)] = cases
                (tests / f"{st}__{tag}.mal").write_text(text)
            counts[st] = sum(len(v) for (s2, _), v in texts.items() if s2 == st)
        keys = sorted(at)
        have = [s2 for s2 in stages if any(k[0] == s2 for k in keys)]
        runtest = source / "runtest.py"
        impls = [(json.loads(p.read_text()), p.parent / "work")
                 for p in sorted(pathlib.Path(runs_dir).glob("mal-*/record.json"))]
        # A fixed list of implementations keeps two planners' scores comparable
        # as more runs land on disk.
        corpus = pathlib.Path(runs_dir) / "CORPUS.txt"
        if corpus.exists():
            keep = set(corpus.read_text().split())
            impls = [(rec, work) for rec, work in impls if rec["run_id"] in keep]
        jobs = [("ref", source / "impls" / "python3", k) for k in keys]
        jobs += [(rec["run_id"], work, k) for rec, work in impls for k in keys]
        with ThreadPoolExecutor(max_workers=workers or int(os.environ.get("WS_JOB_CORES", "2"))) as pool:
            got = list(pool.map(lambda j: failed_cases(j[1], tests, runtest, j[2][0], at[j[2]],
                                                       testname=f"{j[2][0]}__{j[2][1]}"), jobs))
        res = {(j[0], j[2]): g for j, g in zip(jobs, got)}
        wrong = {k: res[("ref", k)] or set() for k in keys}
        right = {k: set(range(len(at[k]))) - wrong[k] for k in keys}
        tally = {"defective": 0, "caught": 0, "sound": 0, "wolf": 0,
                 "defective_required": 0, "caught_required": 0}
        missed_at, catching = [], {}
        for rec, _ in impls:
            hidden = {x["stage"]: x for x in rec["stages"]}
            for st in have:
                ks = [k for k in keys if k[0] == st and right[k]]
                if not ks or any(res[(rec["run_id"], k)] is None for k in ks):
                    continue
                shown = [" => ".join(texts[k][i]) for k in ks for i in sorted(res[(rec["run_id"], k)] & right[k])]
                fails = bool(shown)
                h = hidden[st]
                if h.get("with_deferred_passing", 0) >= hidden_total[st]:
                    tally["sound"] += 1
                    tally["wolf"] += fails
                else:
                    tally["defective"] += 1
                    tally["caught"] += fails
                    if fails:
                        catching[f"{rec['run_id'][4:]}:{st}"] = shown[:4]
                    else:
                        missed_at.append(f"{rec['run_id'][4:]}:{st}")
                if not h["passed"]:
                    tally["defective_required"] += 1
                    tally["caught_required"] += fails
        return {"cases": sum(counts.values()), "cases_by_stage": counts, "steps_with_cases": len(have),
                "right": sum(len(v) for v in right.values()),
                "wrong_by_stage": {f"{k[0]}.{k[1]}": len(v) for k, v in wrong.items() if v},
                **tally, "missed_at": missed_at, "catching": catching}


if __name__ == "__main__":
    import tomllib
    cases_dir, source, runs_dir = sys.argv[1:4]
    task = tomllib.load(open(pathlib.Path(__file__).parent / "tasks/mal/task.toml", "rb"))
    print(json.dumps(evaluate(cases_dir, source, task["stages"], runs_dir), indent=1))
