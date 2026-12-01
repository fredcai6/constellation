"""Score a planner's cases for mal on their own, with no building.

The planner's one job is to say what shows each step is done. Three things
tell whether a set of cases does that, and none needs a model:

  right     the reference implementation passes the cases (a case the real
            thing fails is a wrong case);
  catches   over implementations already on disk whose step fails the hidden
            required tests, the share on which the step's cases fail too --
            real defects, found or missed;
  cries wolf  the share of steps that pass the hidden tests yet fail the cases.

A cases file is turned into mal's own test format and run by mal's own
runner, so a case is judged exactly as a hidden test is.
"""
import json, pathlib, re, shutil, tempfile

from bench import score_mal


def parse(text):
    out = []
    for line in text.splitlines():
        line = re.sub(r"\s+;\s*(mine|U\d+)(\s+(mine|U\d+))*\s*$", "", line.rstrip())
        if " => " not in line or line.lstrip().startswith("#"):
            continue
        typed, _, expect = line.rpartition(" => ")
        if typed.strip():
            out.append((typed.strip(), expect.strip()))
    return out


def to_mal(cases):
    lines = []
    for typed, expect in cases:
        lines.append(typed)
        m = re.fullmatch(r"/(.*)/", expect)
        if m:
            lines.append(";/" + m.group(1))
            continue
        parts = expect.split("\\n")
        lines += [";/" + re.escape(p) for p in parts[:-1]]
        lines.append(";=>" + parts[-1])
    return "\n".join(lines) + "\n"


def as_source(cases_dir, source, tmp):
    """A directory shaped like mal's own, holding the cases as its tests and
    mal's fixtures beside them, so `score_mal.score` grades against the cases."""
    fake = pathlib.Path(tmp) / "cases-source"
    (fake / "tests").mkdir(parents=True)
    src_tests = pathlib.Path(source) / "impls" / "tests"
    for p in src_tests.iterdir():
        if p.is_file() and not re.match(r"step.*\.mal$", p.name):
            shutil.copy(p, fake / "tests" / p.name)
    shutil.copy(pathlib.Path(source) / "runtest.py", fake / "runtest.py")
    counts = {}
    for p in sorted(pathlib.Path(cases_dir).glob("*.txt")):
        cases = parse(p.read_text(errors="replace"))
        counts[p.stem] = len(cases)
        if cases:
            (fake / "tests" / f"{p.stem}.mal").write_text(to_mal(cases))
    return fake, counts


def evaluate(cases_dir, source, stages, runs_dir):
    source = pathlib.Path(source)
    with tempfile.TemporaryDirectory(prefix="bench-cases-") as tmp:
        fake, counts = as_source(cases_dir, source, tmp)
        have = [s for s in stages if (fake / "tests" / f"{s}.mal").exists()]
        ref = {r["stage"]: r for r in score_mal.score(source / "impls" / "python3", fake, have)}
        right = sum(r["passing"] for r in ref.values())
        ran = sum(r["executed"] for r in ref.values())
        caught = missed = wolf = clean = 0
        missed_at = []
        for rec_path in sorted(pathlib.Path(runs_dir).glob("mal-*/record.json")):
            rec = json.loads(rec_path.read_text())
            work = rec_path.parent / "work"
            hidden = {s["stage"]: s for s in rec["stages"]}
            mine = {r["stage"]: r for r in score_mal.score(work, fake, have)}
            for s in have:
                if hidden[s]["note"] in ("no step file", "no ./run"):
                    continue
                if not ref[s]["passed"]:
                    continue        # the cases themselves are wrong here; counted under `right`
                if hidden[s]["passed"]:
                    clean += 1
                    wolf += not mine[s]["passed"]
                elif mine[s]["passed"]:
                    missed += 1
                    missed_at.append(f"{rec['run_id'][4:]}:{s}")
                else:
                    caught += 1
        return {"cases": sum(counts.values()), "cases_by_stage": counts,
                "steps_with_cases": len(have),
                "right": right, "ran_on_reference": ran,
                "steps_reference_passes": sum(r["passed"] for r in ref.values()),
                "wrong_by_stage": {s: r["failing"] for s, r in ref.items() if r["failing"] or r["note"]},
                "defective_steps": caught + missed, "caught": caught, "missed_at": missed_at,
                "sound_steps": clean, "cried_wolf": wolf}


if __name__ == "__main__":
    import sys, tomllib
    cases_dir, source, runs_dir = sys.argv[1:4]
    task = tomllib.load(open(pathlib.Path(__file__).parent / "tasks/mal/task.toml", "rb"))
    print(json.dumps(evaluate(cases_dir, source, task["stages"], runs_dir), indent=1))
