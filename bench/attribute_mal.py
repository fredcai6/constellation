"""Say which role each hidden-test failure of a test-first run belongs to.

A run keeps its cases, the tests generated from them and the code. So every
hidden test it fails can be put in one of four bins without a model:

  no case        no case in that step types this input: the planner never asked
  case wrong     a case types it, and the reference implementation fails that
                 case: the planner asked for the wrong answer
  not built      a case types it and is right, and the run's own test for that
                 case fails: the implementer did not meet the list
  case too weak  a right case types it and the run passes that case, yet the
                 hidden test fails: same input, a different or stricter
                 expectation (often what came before it in the session)

Summed per run, the bins say where a bad run went bad; compared across runs
that share their cases, they say how much of the spread is the planner's.
"""
import json, os, pathlib, re, shutil, subprocess, sys, tempfile, tomllib

from bench import cases_mal

FAILED = re.compile(r"^FAILED TEST \(line (\d+)\): (.*) -> ", re.M)


def norm(s):
    return " ".join(s.split())


def hidden_failures(work, source, stage, extra=("--no-deferrable", "--no-optional")):
    with tempfile.TemporaryDirectory(prefix="bench-attr-") as tmp:
        tmp = pathlib.Path(tmp)
        shutil.copytree(work, tmp / "impl", symlinks=True,
                        ignore=shutil.ignore_patterns(".git", "__pycache__", ".agent-work", "tests", "cases"))
        shutil.copytree(pathlib.Path(source) / "impls" / "tests", tmp / "tests")
        if not (tmp / "impl" / "run").exists() or not (tmp / "impl" / f"{stage}.py").exists():
            return None
        (tmp / "impl" / "run").chmod(0o755)
        try:
            r = subprocess.run([sys.executable, str(pathlib.Path(source) / "runtest.py"), "--continue-after-fail",
                                "--test-timeout", "10", *extra, f"../tests/{stage}.mal", "--", "./run"],
                               cwd=tmp / "impl", capture_output=True, text=True, timeout=600,
                               env={**os.environ, "STEP": stage})
        except subprocess.TimeoutExpired:
            return None
    out = []
    for m in FAILED.finditer(r.stdout):
        try:
            typed = eval(m.group(2))          # the runner prints the input as a Python literal
        except Exception:
            typed = m.group(2)
        out.append(norm(str(typed)))
    return out


def own_failing_lines(work, stage):
    """Line numbers in cases/<stage>.txt whose generated test fails for this run."""
    if not (pathlib.Path(work) / "tests" / f"test_{stage}.py").exists():
        return None
    try:
        r = subprocess.run([sys.executable, "-m", "unittest", f"tests.test_{stage}"], cwd=work,
                           capture_output=True, text=True, timeout=600,
                           env={k: v for k, v in os.environ.items() if k != "PYTHONPATH"})
    except subprocess.TimeoutExpired:
        return None
    return {int(n) for n in re.findall(r"^(?:FAIL|ERROR): test_(?:%s_)?line_(\d+)" % re.escape(stage), r.stdout + r.stderr, re.M)}


def attribute(rundir, source, stages):
    rundir, source = pathlib.Path(rundir), pathlib.Path(source)
    work = rundir / "work"
    bins = {"no case": 0, "case wrong": 0, "not built": 0, "case too weak": 0, "step missing": 0}
    detail = []
    with tempfile.TemporaryDirectory(prefix="bench-attr-ref-") as tmp:
        tests = pathlib.Path(tmp) / "tests"
        tests.mkdir()
        for p in (source / "impls" / "tests").iterdir():
            if p.is_file() and not re.match(r"step.*\.mal$", p.name):
                shutil.copy(p, tests / p.name)
        for stage in stages:
            failing = hidden_failures(work, source, stage)
            if failing is None:
                bins["step missing"] += 1
                continue
            if not failing:
                continue
            path = work / "cases" / f"{stage}.txt"
            rows = []      # (line number, typed, expected)
            for n, raw in enumerate(path.read_text(errors="replace").splitlines() if path.exists() else [], 1):
                got = cases_mal.parse(raw)
                if got:
                    rows.append((n, norm(got[0][0]), got[0][1]))
            wrong = set()
            if rows:
                text, at = cases_mal.to_mal([(t, e) for _, t, e in rows])
                (tests / f"{stage}.mal").write_text(text)
                bad = cases_mal.failed_cases(source / "impls" / "python3", tests, source / "runtest.py", stage, at)
                wrong = {rows[i][0] for i in (bad or set())}
            own = own_failing_lines(work, stage)
            for typed in failing:
                lines = [n for n, t, _ in rows if t == typed]
                if not lines:
                    b = "no case"
                elif all(n in wrong for n in lines):
                    b = "case wrong"
                elif own is not None and any(n in own for n in lines if n not in wrong):
                    b = "not built"
                else:
                    b = "case too weak"
                bins[b] += 1
                detail.append({"stage": stage, "typed": typed[:90], "bin": b})
    return {"bins": bins, "failures": sum(v for k, v in bins.items() if k != "step missing"), "detail": detail}


if __name__ == "__main__":
    S = pathlib.Path(sys.argv[1])
    stages = tomllib.load(open(pathlib.Path(__file__).parent / "tasks/mal/task.toml", "rb"))["stages"]
    for d in sorted(S.glob("runs/mal-tdd-*")) + sorted(S.glob("runs/mal-staged-*")):
        if not (d / "work" / "cases").exists():
            continue
        a = attribute(d, S / "cache/mal", stages)
        json.dump(a, open(d / "attribution.json", "w"), indent=1)
        print(d.name[4:], "| failed", a["failures"], "|", a["bins"], flush=True)
