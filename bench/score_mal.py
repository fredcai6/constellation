"""Grade a mal working directory stage by stage against the hidden tests.

The agent's directory is copied beside a copy of mal's `tests/`, so the
relative fixture paths the tests use (`../tests/inc.mal`) resolve the way they
do upstream and the grading never writes into the directory it grades.
"""
import os, pathlib, re, shutil, subprocess, sys, tempfile

COUNT = re.compile(r"^\s*(\d+): (soft failing|failing|passing|executed) tests", re.M)


def score(workdir, source, stages, stage_timeout=600):
    source = pathlib.Path(source)
    out = []
    with tempfile.TemporaryDirectory(prefix="bench-score-") as tmp:
        tmp = pathlib.Path(tmp)
        shutil.copytree(workdir, tmp / "impl", symlinks=True,
                        ignore=shutil.ignore_patterns(".git", "__pycache__"))
        shutil.copytree(source / "tests", tmp / "tests")
        run = tmp / "impl" / "run"
        for stage in stages:
            row = {"stage": stage, "passed": False, "failing": None,
                   "passing": 0, "soft_failing": None, "executed": 0, "note": ""}
            out.append(row)
            if not run.exists():
                row["note"] = "no ./run"
                continue
            if not (tmp / "impl" / f"{stage}.py").exists():
                row["note"] = "no step file"
                continue
            run.chmod(0o755)
            cmd = [sys.executable, str(source / "runtest.py"), "--continue-after-fail",
                   "--test-timeout", "10", f"../tests/{stage}.mal", "--", "./run"]
            try:
                r = subprocess.run(cmd, cwd=tmp / "impl", capture_output=True, text=True,
                                   timeout=stage_timeout, env={**os.environ, "STEP": stage})
            except subprocess.TimeoutExpired:
                row["note"] = f"grading timed out after {stage_timeout}s"
                continue
            got = {k: int(n) for n, k in COUNT.findall(r.stdout)}
            if "executed" not in got:
                row["note"] = "runner gave no result: " + (r.stdout + r.stderr)[-300:]
                continue
            row.update(failing=got["failing"], passing=got["passing"],
                       soft_failing=got["soft failing"], executed=got["executed"])
            row["passed"] = got["failing"] == 0 and got["passing"] > 0
            if "Exception:" in r.stdout:
                row["passed"] = False
                row["note"] = "runner stopped early on an exception"
    return out
