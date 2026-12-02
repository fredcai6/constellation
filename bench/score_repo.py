"""Grade a repo task: the merged change's own tests, run against the agent's work.

A repo task is a closed change in one of Tommy's repositories. The agent
starts from a snapshot of the commit before the change (`base`) and the
statement in ISSUE.md. Grading copies the change's test files (`hidden`, as
they stood at `answer`) over the work and runs them. Two numbers come out:

- targets: tests that pass at `answer` and do not pass at `base` -- the
  behaviour the change had to add. A target passing in the work is earned.
- regressions: tests outside `hidden` that pass at `base` and fail in the
  work, run from `base`'s own copies of those files, so an agent that edits
  an existing test cannot hide a regression with it.

Both reference sets come from the source repo itself and are cached in the
task directory (`reference.json`), so they are computed once per task.
"""
import json, pathlib, shutil, subprocess, tempfile, xml.etree.ElementTree as ET

SKIP = shutil.ignore_patterns(".git", ".venv", "__pycache__", ".pytest_cache",
                              ".agent-work", ".worktrees", "node_modules")


def git(repo, *a):
    return subprocess.run(["git", *a], cwd=repo, check=True, capture_output=True).stdout


def snapshot(repo, rev, dest):
    """The tracked tree of `repo` at `rev`, with no history."""
    dest.mkdir(parents=True, exist_ok=True)
    tar = subprocess.run(["git", "archive", rev], cwd=repo, check=True, capture_output=True).stdout
    subprocess.run(["tar", "-x", "-C", str(dest)], input=tar, check=True)


def overlay(repo, rev, paths, dest):
    """Write each of `paths` as it stood at `rev` into `dest`."""
    for rel in paths:
        out = dest / rel
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(git(repo, "show", f"{rev}:{rel}"))


def pytest(task, tree, files, timeout=900):
    """Outcome of every test pytest collects from `files`: id -> passed."""
    xml = tree / ".bench-junit.xml"
    cmd = [task["python"], "-m", "pytest", "-q", "-p", "no:cacheprovider",
           f"--junitxml={xml}", "-o", "junit_family=xunit2", *files]
    try:
        r = subprocess.run(cmd, cwd=tree, capture_output=True, text=True, timeout=timeout,
                           env={**_env(task, tree)})
        tail = (r.stdout + r.stderr)[-3000:]
    except subprocess.TimeoutExpired:
        return {}, "timeout"
    if not xml.exists():
        return {}, tail
    got = {}
    for case in ET.parse(xml).getroot().iter("testcase"):
        tid = f'{case.get("classname")}::{case.get("name")}'
        bad = any(child.tag in ("failure", "error", "skipped") for child in case)
        got[tid] = not bad
    return got, tail


def _env(task, tree):
    import os
    env = {k: v for k, v in os.environ.items() if k not in ("PYTEST_PLUGINS", "PYTHONPATH", "VIRTUAL_ENV")}
    if task.get("pythonpath"):
        env["PYTHONPATH"] = ":".join(str(tree / p) for p in task["pythonpath"])
    return env


def others(tree, hidden):
    """Test files in the tree that the change did not touch."""
    hidden = set(hidden)
    return sorted(str(p.relative_to(tree)) for p in (tree / "tests").rglob("test_*.py")
                  if str(p.relative_to(tree)) not in hidden)


def reference(task, taskdir):
    """Targets and the base's passing tests, computed once from the source repo."""
    cache = taskdir / "reference.json"
    if cache.exists():
        return json.load(open(cache))
    repo, hidden = task["repo"], task["hidden"]
    tests = [h for h in hidden if pathlib.Path(h).name.startswith("test_")]
    with tempfile.TemporaryDirectory() as tmp:
        tmp = pathlib.Path(tmp)
        snapshot(repo, task["answer"], tmp / "answer")
        at_answer, _ = pytest(task, tmp / "answer", tests)
        snapshot(repo, task["base"], tmp / "base")
        rest = others(tmp / "base", hidden)
        base_rest, _ = pytest(task, tmp / "base", rest)
        overlay(repo, task["answer"], hidden, tmp / "base")
        at_base, _ = pytest(task, tmp / "base", tests)
    ref = {"targets": sorted(t for t, ok in at_answer.items() if ok and not at_base.get(t)),
           "answer_failing": sorted(t for t, ok in at_answer.items() if not ok),
           "base_passing_elsewhere": sorted(t for t, ok in base_rest.items() if ok),
           "other_files": rest}
    json.dump(ref, open(cache, "w"), indent=1)
    return ref


def score(task, taskdir, work):
    """Targets earned and regressions in `work`, graded in a copy."""
    ref = reference(task, taskdir)
    repo, hidden = task["repo"], task["hidden"]
    tests = [h for h in hidden if pathlib.Path(h).name.startswith("test_")]
    with tempfile.TemporaryDirectory() as tmp:
        tree = pathlib.Path(tmp) / "work"
        shutil.copytree(work, tree, symlinks=True, ignore=SKIP)
        overlay(repo, task["answer"], hidden, tree)
        got, tail = pytest(task, tree, tests)
        overlay(repo, task["base"], ref["other_files"], tree)
        rest, rest_tail = pytest(task, tree, ref["other_files"])
    earned = [t for t in ref["targets"] if got.get(t)]
    regressed = [t for t in ref["base_passing_elsewhere"] if not rest.get(t)]
    return {"targets_passing": len(earned), "targets_total": len(ref["targets"]),
            "targets_failing": sorted(set(ref["targets"]) - set(earned)),
            "regressions": len(regressed), "regressed": regressed,
            "others_total": len(ref["base_passing_elsewhere"]),
            "hidden_tail": tail if len(earned) < len(ref["targets"]) else "",
            "others_tail": rest_tail if regressed else ""}
