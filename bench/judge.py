"""An outside reading of a repo-task run, by one agent that is not part of the engine.

    python3 -m bench.judge <runs dir> <run id> [--model sonnet]

Tests say whether the change behaves; they do not say whether it is complete
against the issue, whether a later agent could read why it is built the way
it is, or whether it fits the repository. One fixed reader answers those for
every arm alike, from the issue, the run's diff against the base, the grade,
and one accepted solution shown as a reference and not as the answer key.
The reader is of a different model family from the runs it reads, so it
does not grade its own kind of work. It writes `judge.json` beside the record.
"""
import argparse, json, pathlib, shutil, subprocess, tempfile, tomllib

from bench import score_repo

HERE = pathlib.Path(__file__).resolve().parent

PROMPT = """You are reviewing one attempt at a change to a repository. You are not part of the system that made it, and you are reading attempts by several systems with the same questions.

In this directory:
- ISSUE.md: what was asked.
- work/: the repository as the attempt left it. Read it; run its tests with `{python} -m pytest -q` if useful. Change nothing.
- attempt.diff: the attempt's change against the starting point.
- reference.diff: one accepted solution, merged by the owner. It is a reference for what the change involved, not the answer key: a different design that does what the issue asks is fine.
- GRADE.json: the owner's own tests for this change run against the attempt (targets passing of total), and tests elsewhere that passed before and fail now (regressions), with the names of failing ones.

Answer each question with a score from 1 to 5 and the evidence (file and line, or what you ran):

1. complete: does the attempt do everything ISSUE.md asks? List each required behaviour that is missing or wrong. Use GRADE.json's failing tests as leads, and say for each whether it is a real gap or only a naming or shape difference the issue left open.
2. notes: could a later agent learn from the code itself what it does and why it was built this way: docstrings and comments that carry the reason, known limits stated, docs the change made stale brought up to date?
3. scope: did it add behaviour ISSUE.md did not ask for (options, modes, rewrites of working code, speculative generality)? List each addition and whether the issue or the repository's own needs justify it.
4. fit: does it fit the repository: its conventions, its structure, its own agent guide; no dead code, no duplication of something that existed?
5. defects: anything that would break in real use and that the tests do not reach.

Write your answer as JSON to judge.json in this directory and nothing else:
{{"complete": {{"score": n, "gaps": ["..."]}}, "notes": {{"score": n, "evidence": "..."}}, "scope": {{"score": n, "additions": ["..."]}}, "fit": {{"score": n, "evidence": "..."}}, "defects": ["..."], "summary": "two or three sentences"}}"""


def diff(base_tree, work_tree):
    r = subprocess.run(["git", "diff", "--no-index", "--stat", "-p", "--", str(base_tree), str(work_tree)],
                       capture_output=True, text=True)
    return r.stdout.replace(str(base_tree), "a").replace(str(work_tree), "b")


def judge(rundir, model="sonnet", timeout=1800):
    rec = json.load(open(rundir / "record.json"))
    from bench.run import task_dir
    taskdir = task_dir(rec["task"])
    task = tomllib.load(open(taskdir / "task.toml", "rb"))
    with tempfile.TemporaryDirectory() as tmp:
        tmp = pathlib.Path(tmp)
        shutil.copy(taskdir / "ISSUE.md", tmp / "ISSUE.md")
        shutil.copytree(rundir / "work", tmp / "work", symlinks=True, ignore=score_repo.SKIP)
        score_repo.snapshot(task["repo"], task["base"], tmp / "base")
        # files the bench wrote or rewrote are not the attempt's change
        for name in ("TASK.md", "ISSUE.md", "ASK.md", "SPEC.md", "NOTES.md"):
            (tmp / "work" / name).unlink(missing_ok=True)
        for name in ("constellation.toml", ".gitignore"):
            for side in ("base", "work"):
                (tmp / side / name).unlink(missing_ok=True)
        (tmp / "attempt.diff").write_text(diff(tmp / "base", tmp / "work"))
        (tmp / "reference.diff").write_text(subprocess.run(
            ["git", "diff", task["base"], task["answer"]], cwd=task["repo"],
            capture_output=True, text=True).stdout)
        sc = rec["repo_score"]
        (tmp / "GRADE.json").write_text(json.dumps({k: sc[k] for k in (
            "targets_passing", "targets_total", "targets_failing", "regressions", "regressed")}, indent=1))
        shutil.rmtree(tmp / "base")
        r = subprocess.run(["claude", "-p", PROMPT.format(python=task["python"]), "--model", model,
                            "--allowedTools", "Bash", "Read", "Write", "Grep", "Glob",
                            "--setting-sources", "project", "--strict-mcp-config",
                            "--output-format", "json"],
                           cwd=tmp, capture_output=True, text=True, timeout=timeout)
        out = tmp / "judge.json"
        got = json.load(open(out)) if out.exists() else {"error": (r.stdout + r.stderr)[-2000:]}
    try:
        meta = json.loads(r.stdout)
        got["judge_cost_usd"] = meta.get("total_cost_usd")
    except ValueError:
        pass
    got["judge_model"] = model
    json.dump(got, open(rundir / "judge.json", "w"), indent=1)
    return got


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("out")
    ap.add_argument("run_ids", nargs="+")
    ap.add_argument("--model", default="sonnet")
    a = ap.parse_args()
    for rid in a.run_ids:
        got = judge(pathlib.Path(a.out) / rid, a.model)
        print(rid, json.dumps({k: (v.get("score") if isinstance(v, dict) else v)
                               for k, v in got.items() if k != "defects"}), flush=True)


if __name__ == "__main__":
    main()
