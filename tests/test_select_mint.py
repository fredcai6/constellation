"""The impasse guard that decides whether a `rework` was decided at a
panel-bearing transition.

`select` and its `panelists` mint are gone (ruling, 2026-09-25): `work`'s own
transition -- `review` -- is a declared two-voices step now, the same shape
as run-an-issue's plan seam, and its panel is the assembly's own three
readers on the opening round or the single `rework:` reader after
(`[rework-panel]`, engine/cli.py). `test_gate_declared_panel.py` covers that
declaration directly.

What is left here is the regression `_panel_judged_rework` guards against:
`_drive_gate_through` drives the real forms to a third revise, which is the
only way to see whether the guard still recognizes the review step once it
moved from a `select`-minted step in its own segment to `work`'s own
declared transition.
"""

from engine import cli, run as runmod
from test_nesting import _fill, _fill_implement, _response
from test_verdict_panels import _fill_review


def _drive_one_revise(gid, n):
    """One implement round and a revise from every panelist the round's own
    declared panel names (the opening round's three, or the single `rework:`
    reader after -- a round with a panelist outstanding does not route)."""
    _fill_implement(gid, runmod.state(gid)["current"]["id"])
    cli.main([gid, "submit"])
    review = runmod.state(gid)["current"]["id"]
    panel = next(s for s in runmod.state(gid)["steps"]
                if s["id"] == review).get("panel") or []
    for i in range(1, len(panel) + 1):
        panelist = f"{gid}.{review}.p{i}"
        cli.main(["open", "give-a-verdict", "--parent", gid, "--step", f"{review}.p{i}"])
        _fill_review(panelist, "revise", f"gap: the spec asks for something untestable ({n})")
        cli.main([panelist, "submit"])
        cli.main([panelist, "close"])


def _drive_gate_through(gid, rounds):
    """`rounds` revise rounds on one diff, driven through the real forms."""
    cli.main(["open", "run-a-gate", "--id", gid])
    for n in range(1, rounds + 1):
        _drive_one_revise(gid, n)
    return gid


def test_a_revise_carries_its_findings_and_the_third_pauses_the_gate(workdir, capsys):
    """`_panel_judged_rework` decides whether a rework was decided at a
    panel-bearing transition -- if it was, the fresh round carries the
    panel's findings. Driven through the real forms: two revises each mint an
    implement round holding that round's findings, and the third reaches
    `round-cap` (3) and pauses instead of minting a fourth."""
    cli.main(["open", "run-a-gate", "--id", "g1"])
    for n in (1, 2):
        _drive_one_revise("g1", n)
        st = runmod.state("g1")
        assert st["current"]["form"] == "skills/implementer/forms/IMPLEMENT.toml"
        assert f"untestable ({n})" in st["current"]["prefill"]["findings"]
    _drive_one_revise("g1", 3)
    capsys.readouterr()
    st = runmod.state("g1")
    assert any(runmod.paused(s) for s in st["steps"])       # the marker
    assert st["current"]["prefill"]["paused"] == "g1"       # the ask, standing
    assert "untestable (3)" in st["current"]["prefill"]["findings"]
    # no fourth implement round was minted
    assert [s.get("form") for s in st["steps"]].count(
        "skills/implementer/forms/IMPLEMENT.toml") == 3


def test_an_amended_transition_still_reads_a_declared_form(workdir, capsys):
    """`amend add --transition` mints a step no agent can fill (no form, no
    panel, no dispatch) unless it carries the target segment's own declared
    transition. Driven against `close`, whose transition names a plain
    `form` with no panel at all."""
    cli.main(["open", "run-a-gate", "--id", "g1"])
    _fill_implement("g1", "work-1")
    cli.main(["g1", "submit"])
    capsys.readouterr()

    cli.main(["g1", "amend", "add", "--transition", "--segment", "close",
              "--reason", "catching up with the template"])
    capsys.readouterr()

    asm = runmod.load_assembly("run-a-gate")
    seg = next(s for s in asm["segment"] if s["id"] == "close")
    declared = seg.get("transition", {}).get("form")
    minted = [s for s in runmod.state("g1")["steps"]
              if s["segment"] == "close" and s.get("source") == "amend"]
    assert minted[-1].get("form") == declared
