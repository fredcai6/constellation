"""A run-a-gate child runs with no persistent gate agent: no `conductor`, a
revise is another implement round, and the implementer closes it. The claims
it authored on IMPLEMENT return as written -- never synthesized from checks.
Drives the real assemblies, reusing test_nesting's/test_rework's fixtures."""

import tomllib

from engine import cli, run as runmod
from test_nesting import _dispatch_review, _fill, _fill_implement, _response
from test_rework import _mint_n_gates

CLAIM = '\n[[claims]]\nobligation = "o1"\ndisposition = "satisfied"\nroot = "pytest tests/x"\n'


def _gate():
    _mint_n_gates(1)
    cli.main(["open", "run-a-gate", "--parent", "issue17", "--step", "g1"])
    return "issue17.g1"


def test_assembly_has_no_conductor_and_close_is_the_implementers():
    asm = runmod.load_assembly("run-a-gate")
    assert "conductor" not in asm
    assert asm["segment"][-1]["transition"]["filler"] == "implementer"


def test_a_repaired_gate_closes_with_the_implementers_own_claims(workdir, capsys):
    child = _gate()
    _fill(_response(child), 'change = "first"\ndeviations = "waived: none"\n' + CLAIM)
    cli.main([child, "submit"])
    _dispatch_review(child, "revise", "blocking: gap in tests")
    st = runmod.state(child)
    assert st["current"]["form"].endswith("IMPLEMENT.toml")      # repair = implement round
    _fill(_response(child), 'change = "repaired"\ndeviations = "waived: none"\n' + CLAIM)
    cli.main([child, "submit"])
    _dispatch_review(child)
    st = runmod.state(child)
    assert st["current"]["form"] == "forms/GATE_CLOSE.toml"
    assert runmod.role_of(runmod.load_assembly("run-a-gate"), st["current"]) == "implementer"
    _fill(_response(child), 'residue = "none"\n')
    cli.main([child, "submit"])
    summary = cli._summary(runmod.state(child))
    assert summary["change"] == "repaired"
    assert summary["claims"][0]["obligation"] == "o1"


def test_a_gate_without_claims_returns_none_not_a_synthesized_one(workdir, capsys):
    child = _gate()
    _fill_implement(child, runmod.state(child)["current"]["id"])
    cli.main([child, "submit"])
    assert cli._summary(runmod.state(child))["claims"] == []


def test_ask_form_lives_with_the_implementer():
    from pathlib import Path
    root = Path(cli.__file__).resolve().parent.parent
    assert (root / "skills/implementer/forms/ASK.toml").is_file()
    assert "gate-conductor" not in (root / "skills/implementer/forms/ASK.toml").read_text()


def _at_close(child):
    _fill(_response(child), 'change = "c"\ndeviations = "waived: none"\n' + CLAIM)
    cli.main([child, "submit"])
    _dispatch_review(child)
    return runmod.state(child)


def test_close_seam_recovers_from_an_interruption(workdir, capsys):
    """Interrupted at the close seam: state is a pure read of the journal, so a
    fresh reading (a new process) stands on the same close step, and finishing
    it still returns the implement round's claims."""
    child = _gate()
    first = _at_close(child)
    again = runmod.state(child)                     # a "restarted" reader
    assert again["current"] == first["current"]
    assert again["current"]["form"] == "forms/GATE_CLOSE.toml"
    _fill(_response(child), 'residue = "none"\n')
    cli.main([child, "submit"])
    assert cli._summary(runmod.state(child))["claims"][0]["obligation"] == "o1"


def test_old_conductor_stamped_child_is_still_read(workdir, capsys):
    """A child journal minted before this change stamps conductor =
    "gate-conductor" on its run record; it must read and walk as before."""
    child = _gate()
    jpath = cli.journal.journal_path(child)
    text = jpath.read_text()
    assert 'conductor = ""' in text
    jpath.write_text(text.replace('conductor = ""', 'conductor = "gate-conductor"', 1))
    st = runmod.state(child)
    assert st["current"]["form"].endswith("IMPLEMENT.toml")
    assert runmod.role_of(runmod.load_assembly("run-a-gate"), st["current"]) == "implementer"
    _fill_implement(child, st["current"]["id"])
    cli.main([child, "submit"])
    assert runmod.state(child)["current"]["id"]


def test_cli_and_pi_runners_share_one_assembly_and_brief(workdir, monkeypatch, capsys):
    """The handoff differs only in the runner string; role, lead and the
    brief the close-filler gets are the same under either."""
    child = _gate()
    st = _at_close(child)
    step, asm = st["current"], runmod.load_assembly("run-a-gate")
    seen = []
    monkeypatch.setattr(cli.checkrun, "spawn_form_filler",
                        lambda cmds, brief, runner, *a, **k: seen.append((runner, brief)))
    for runner in ("claude-cli", "pi:anthropic/sonnet"):
        monkeypatch.setattr(cli, "_runner", lambda tier, r=runner: r)
        cli._drive_form_filler(child, st, asm, step, cli._load_form(asm, step["form"], child, step["id"]))
        cli.journal.read(child)
    assert [r for r, _ in seen] == ["claude-cli", "pi:anthropic/sonnet"]
    assert seen[0][1].replace("claude-cli", "R") == seen[1][1].replace("pi:anthropic/sonnet", "R") and "implementer" in seen[0][1]
    parent_asm = runmod.load_assembly("run-an-issue")
    pst = runmod.state("issue17")
    gstep = next(s for s in pst["steps"] if s.get("dispatches") == "run-a-gate")
    assert cli._dispatch_descriptor("issue17", parent_asm, gstep)[0] == "implementer"


def test_unbacked_implement_claim_is_a_blocking_finding_and_reworks(workdir, capsys):
    asm = runmod.load_assembly("run-a-gate")
    crit = " ".join(p["criteria"] for p in asm["segment"][0]["transition"]["panel"]
                    if p.get("criteria"))
    assert "claims" in crit and "unbacked claim is a blocking finding" in crit
    child = _gate()
    _fill(_response(child), 'change = "x"\ndeviations = "waived: none"\n' + CLAIM)
    cli.main([child, "submit"])
    _dispatch_review(child, "revise", "blocking: claim o1 is unbacked -- no run shown")
    st = runmod.state(child)
    assert st["current"]["form"].endswith("IMPLEMENT.toml")
    assert "unbacked" in st["current"]["prefill"]["findings"]


# [parent-entry-structural-gate]
# Rationale: the first evidence boundary of "no gate agent": entering at the
#   parent's gate-dispatch step, one `drive` walks work, a revised review,
#   repair, a passing review, the implementer's close and the parent return,
#   and the only model processes are focused workers (a form filler or a
#   panelist), each of which stops after its assigned step. A whole-child
#   process would show as one dispatch of the gate itself -- asserted absent.
_WORKER = r'''
import os, pathlib, re, sys
brief = sys.argv[1]
marker = pathlib.Path({marker!r}); marker.mkdir(parents=True, exist_ok=True)
(marker / f"{{os.getpid()}}.brief").write_text(brief)
os.environ["CONSTELLATION_SESSION"] = str(os.getpid())
from engine import cli, run as runmod
m = re.search(r"your response form: (\S+)", brief)
if m:
    dest = pathlib.Path(m.group(1))
    t = dest.read_text()
    t = re.sub(r'^(\w+) = """\n"""$', lambda g: g.group(1) + ' = """\nwork\n"""', t, flags=re.M)
    t = re.sub(r'^(\w+) = ""$', lambda g: g.group(1) + ' = "waived: none"', t, flags=re.M)
    dest.write_text(t)
    cli.main([re.search(r"spine (\S+) submit", brief).group(1), "submit"])
else:
    cid = re.search(r"brief -- (\S+)", brief).group(1)
    st = runmod.state(cid)
    first = not (marker / "revised").exists() and ".p" in cid
    if first:
        (marker / "revised").write_text("x")
    verdict = "revise" if (marker / "revised").read_text() and first else "pass"
    findings = "blocking: gap in tests" if verdict == "revise" else "none: waived: clean"
    dest = cli._response_path(st, st["current"])
    dest.write_text('verify = "read it"\nfindings = "%s"\nverdict = "%s"\n' % (findings, verdict))
    cli.main([cid, "submit"])
    cli.main([cid, "close"])
'''


def test_parent_drive_walks_the_structural_gate_with_only_focused_workers(
        workdir, capsys, monkeypatch):
    import json, pathlib, sys
    from engine import checks as checkrun, journal
    monkeypatch.setattr(checkrun, "WAIT_POLL", 0.05)
    marker = workdir / "spawned"
    entry = [sys.executable, "-c", _WORKER.format(marker=str(marker)), "{brief}"]
    _mint_n_gates(1)
    tree = cli._tree_info("issue17", runmod.state("issue17"))[0]
    (pathlib.Path(tree) / "constellation.toml").write_text(
        '[roles]\nimplementer = "standard"\n\n[commands]\ndispatch = ' + json.dumps(entry) + "\n")
    monkeypatch.setenv("PYTHONPATH", str(pathlib.Path(cli.__file__).resolve().parent.parent))
    capsys.readouterr()
    cli.main(["issue17", "drive", "--for", "120"])
    capsys.readouterr()
    pst = runmod.state("issue17")
    assert "issue17.g1" in pst["returns_by_child"]            # parent return
    child = journal.read("issue17.g1")
    kinds = [e for e in journal.read("issue17") if e.get("kind") == "dispatch-started"]
    assert not any(e.get("child") == "issue17.g1" for e in kinds)   # no whole-gate process
    steps = [e["step"] for e in child if e.get("kind") == "submit"]
    assert any(s.startswith("work") for s in steps) and len(
        [s for s in steps if s.startswith("work")]) >= 2     # work, then a repair round
    assert any(e.get("kind") == "closed" for e in child)
    assert (marker / "revised").exists()
