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


def failed_cases(impl, tests_dir, runtest, stage, at, timeout=300):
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
                                f"../tests/{stage}.mal", "--", "./run"], cwd=tmp / "impl",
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
        at, counts = {}, {}
        for p in sorted(pathlib.Path(cases_dir).glob("*.txt")):
            cases = parse(p.read_text(errors="replace"))
            counts[p.stem] = len(cases)
            if cases and p.stem in stages:
                text, at[p.stem] = to_mal(cases)
                (tests / f"{p.stem}.mal").write_text(text)
        have = [s for s in stages if s in at]
        runtest = source / "runtest.py"
        impls = [(json.loads(p.read_text()), p.parent / "work")
                 for p in sorted(pathlib.Path(runs_dir).glob("mal-*/record.json"))]
        # A fixed list of implementations keeps two planners' scores comparable
        # as more runs land on disk.
        corpus = pathlib.Path(runs_dir) / "CORPUS.txt"
        if corpus.exists():
            keep = set(corpus.read_text().split())
            impls = [(rec, work) for rec, work in impls if rec["run_id"] in keep]
        jobs = [("ref", None, source / "impls" / "python3", s) for s in have]
        jobs += [(rec["run_id"], rec, work, s) for rec, work in impls for s in have]
        with ThreadPoolExecutor(max_workers=workers or int(os.environ.get("WS_JOB_CORES", "2"))) as pool:
            got = list(pool.map(lambda j: failed_cases(j[2], tests, runtest, j[3], at[j[3]]), jobs))
        res = {(j[0], j[3]): g for j, g in zip(jobs, got)}
        wrong = {s: res[("ref", s)] or set() for s in have}
        right = {s: set(range(len(at[s]))) - wrong[s] for s in have}
        tally = {"defective": 0, "caught": 0, "sound": 0, "wolf": 0,
                 "defective_required": 0, "caught_required": 0}
        missed_at, catching = [], {}
        texts = {s: parse((pathlib.Path(cases_dir) / f"{s}.txt").read_text(errors="replace")) for s in have}
        for rec, _ in impls:
            hidden = {s["stage"]: s for s in rec["stages"]}
            for s in have:
                bad = res[(rec["run_id"], s)]
                if bad is None or not right[s]:
                    continue
                h = hidden[s]
                fails = bool(bad & right[s])
                sound_all = h.get("with_deferred_passing", 0) >= hidden_total[s]
                if sound_all:
                    tally["sound"] += 1
                    tally["wolf"] += fails
                else:
                    tally["defective"] += 1
                    tally["caught"] += fails
                    if fails:   # which right cases showed the defect, for reading afterwards
                        catching[f"{rec['run_id'][4:]}:{s}"] = [
                            " => ".join(texts[s][i]) for i in sorted(bad & right[s])[:4]]
                    if not fails:
                        missed_at.append(f"{rec['run_id'][4:]}:{s}")
                if not h["passed"]:
                    tally["defective_required"] += 1
                    tally["caught_required"] += fails
        return {"cases": sum(counts.values()), "cases_by_stage": counts, "steps_with_cases": len(have),
                "right": sum(len(v) for v in right.values()),
                "wrong_by_stage": {s: len(v) for s, v in wrong.items() if v},
                **tally, "missed_at": missed_at, "catching": catching}


if __name__ == "__main__":
    import tomllib
    cases_dir, source, runs_dir = sys.argv[1:4]
    task = tomllib.load(open(pathlib.Path(__file__).parent / "tasks/mal/task.toml", "rb"))
    print(json.dumps(evaluate(cases_dir, source, task["stages"], runs_dir), indent=1))
