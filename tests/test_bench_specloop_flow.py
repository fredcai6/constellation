"""The spec loop's hand-offs, driven with a stand-in for every agent: the
plan is checked by script, the planner gets one round, what that leaves goes
to the orchestrator, a reviewer reads the plan once, and each role runs on
the model the role table gives it.

No model is called. See: bench/run.py `run_specloop`
"""
import json
import pathlib
import subprocess
import sys
import textwrap

from bench import run

FAKE = textwrap.dedent('''
    import json, pathlib, sys
    state, agent, model, brief = pathlib.Path(sys.argv[1]), sys.argv[2], sys.argv[3], sys.argv[4]
    seen = json.loads(state.read_text()) if state.exists() else []
    head = brief[:60]
    opening = next(r for r in ("spec-writer", "plan reviewer", "planner", "orchestrator", "test writer",
                               "implementer", "reviewer") if r in head)
    seen.append([opening, agent, model])
    state.write_text(json.dumps(seen))
    put = lambda name, text: (pathlib.Path(name).parent.mkdir(parents=True, exist_ok=True),
                              pathlib.Path(name).write_text(text))
    GOOD = "S2 needs S1\\nSlice 1 (S1, S2): counts.\\nSlice 2 (S3): descriptor.\\n"
    if opening == "spec-writer":
        put("SPEC.md", "## Clauses\\n- **S1** one\\n- **S2** two\\n- **S3** three\\n")
    elif opening == "planner" and "found the problems" not in brief:
        put("PLAN.md", "Slice 1 (S1, S2): counts.\\n")                 # S3 left out
    elif opening == "planner" and "by script" in brief:
        put("PLAN.md", "Slice 1 (S1, S2, S2): counts.\\n")             # still wrong
    elif opening == "planner":
        put("PLAN.md", GOOD)                                           # after the reviewer
    elif opening == "orchestrator":
        put("PLAN.md", "Slice 1 (S1, S2, S3): everything.\\n")
        put("RULING.md", "One slice: the planner could not place S3.")
    elif opening == "plan reviewer":
        put("PLAN_REVIEW.md", "- Slice 1 is not whole: S3 stands apart from S1 and S2.\\n")
    elif opening == "test writer":
        put("tests/intent/test_intent.py", "def test_S1_holds():\\n    assert True\\n")
    elif opening == "implementer":
        put("built.txt", "built\\n")
    elif opening == "reviewer":
        put("REVIEW.md", "Missing\\n- none\\nBeyond the spec\\n- none\\nDefects\\n- none\\n")
''')


def test_the_plan_step_checks_fixes_goes_up_and_is_read_once(tmp_path, monkeypatch):
    src = tmp_path / "src"
    src.mkdir()
    (src / "README.md").write_text("a repository\n")
    git = lambda *a: subprocess.run(["git", *a], cwd=src, check=True, capture_output=True, text=True).stdout
    git("init", "--quiet"); git("add", "-A")
    git("-c", "user.email=t@example.com", "-c", "user.name=t", "commit", "--quiet", "-m", "base")
    taskdir = tmp_path / "task"
    taskdir.mkdir()
    (taskdir / "ASK.md").write_text("make it count\n")
    task = {"kind": "repo", "repo": str(src), "base": git("rev-parse", "HEAD").strip(), "python": sys.executable}
    fake, state = tmp_path / "fake.py", tmp_path / "seen.json"
    fake.write_text(FAKE)
    monkeypatch.setattr(run, "agent_cmd", lambda ns, workdir, task, model, brief:
                        [sys.executable, str(fake), str(state), ns.agent, model, brief])
    monkeypatch.setattr(run, "ROLES", {"planner": "gpt-6-sol", "orchestrator": "gpt-6-sol"})
    monkeypatch.setattr(run.measure, "cost_so_far", lambda *a, **k: 0)
    real_sleep = run.time.sleep
    monkeypatch.setattr(run.time, "sleep", lambda s: real_sleep(0.05))
    monkeypatch.delenv("BENCH_STATEMENT", raising=False)
    rundir, workdir = tmp_path / "record", tmp_path / "work" / "w"
    rundir.mkdir(); workdir.parent.mkdir()
    limits = run.Limits(workdir, 5.0, 600, "pi")

    got = run.run_specloop(task, taskdir, src, workdir, "qwen4-high", limits, rundir)

    plan = got["plan"]
    assert plan["builder"] == "qwen4-high" and plan["hours"] == 2
    assert any("S3 is in no slice" in p for p in plan["check_first"])
    assert plan["rulings"] == 1
    assert "could not place S3" in (rundir / "RULINGS.md").read_text()
    assert plan["review_items"] == 1
    assert plan["check_last"] == [] and plan["slices"] == [2, 1] and plan["needs"] == 1
    assert (rundir / "PLAN.md").read_text().startswith("S2 needs S1")
    assert not (workdir / "RULING.md").exists() and not (workdir / "PLAN_REVIEW.md").exists()
    seen = json.loads(state.read_text())
    order = [s[0] for s in seen]
    assert order == ["spec-writer", "planner", "planner", "orchestrator", "plan reviewer", "planner",
                     "test writer", "implementer", "reviewer"]
    on = {(o, a, m) for o, (_, a, m) in zip(order, seen)}
    assert ("planner", "codex", "gpt-6-sol") in on and ("orchestrator", "codex", "gpt-6-sol") in on
    assert ("implementer", "pi", "qwen4-high") in on and ("spec-writer", "pi", "qwen4-high") in on
    assert limits.agents == {"pi", "codex"}
    assert got["roles"]["planner"] == "gpt-6-sol" and got["roles"]["implementer"] == "qwen4-high"
