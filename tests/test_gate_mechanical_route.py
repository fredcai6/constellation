"""run-a-gate's review is routed by the engine alone: no ROUTE form, no
judgment filled. Each test drives a real gate run with real panelist
submits (offline; the panel's verdicts are the only inputs)."""

from conftest import REPO
from engine import cli, journal, run as runmod
from test_verdict_panels import (
    _fill_implement, _fill_review, _open_gate, _open_panelist, _review_step,
)


def _panel_returns(gid, step, verdicts, findings="gap: the bound is off"):
    for n, verdict in enumerate(verdicts, 1):
        panelist = _open_panelist(gid, step, n)
        _fill_review(panelist, verdict, findings if verdict == "revise" else "none: waived: clean")
        cli.main([panelist, "submit"])
        cli.main([panelist, "close"])


def test_no_route_form_ships_for_gates():
    assert not (REPO / "assemblies/run-a-gate/forms/ROUTE.toml").exists()
    review = next(s for s in runmod.load_assembly("run-a-gate")["segment"]
                  if s["id"] == "work")["transition"]
    assert "form" not in review


def test_a_pass_walks_the_gate_to_its_close(workdir, capsys):
    _open_gate()
    review = _review_step("g1")
    _panel_returns("g1", review, ["pass", "pass", "pass"])
    st = runmod.state("g1")
    assert st["current"]["segment"] == "close"
    assert review in st["done"]


def test_a_revise_sends_the_findings_into_another_implement_round(workdir, capsys):
    _open_gate()
    review = _review_step("g1")
    _panel_returns("g1", review, ["pass", "revise", "pass"])
    st = runmod.state("g1")
    assert st["current"]["form"] == "skills/implementer/forms/IMPLEMENT.toml"
    assert "gap: the bound is off" in st["current"]["prefill"]["findings"]


def test_three_sent_back_rounds_pause_the_gate_up_with_no_fourth_round(workdir, capsys):
    cli.main(["open", "run-a-gate", "--id", "g1"])
    for _ in range(3):
        _fill_implement("g1")
        cli.main(["g1", "submit"])
        _panel_returns("g1", _review_step("g1"), ["revise"] * len(
            next(s for s in runmod.state("g1")["steps"]
                 if s["id"] == _review_step("g1"))["panel"]))
    st = runmod.state("g1")
    assert any(runmod.paused(s) for s in st["steps"])
    forms = [s.get("form") for s in st["steps"]]
    assert forms.count("skills/implementer/forms/IMPLEMENT.toml") == 3


def test_a_refused_round_is_not_routed_and_does_not_reach_close(workdir, capsys):
    _open_gate()
    review = _review_step("g1")
    panel = next(s for s in runmod.state("g1")["steps"] if s["id"] == review)["panel"]
    for n in range(1, len(panel)):
        panelist = _open_panelist("g1", review, n)
        _fill_review(panelist, "pass")
        cli.main([panelist, "submit"])
        cli.main([panelist, "close"])
    journal.append("g1", "return", step=review, child=f"g1.{review}.p{len(panel)}",
                   fields={"verify": "x", "findings": "waived: clean", "verdict": "sound"})
    st = runmod.state("g1")
    assert st["current"]["id"] == review
    assert review not in st["done"]


def test_reviewer_form_names_no_gate_conductor_or_route_form():
    text = (REPO / "skills/reviewer/forms/REVIEW.toml").read_text().lower()
    for stale in ("gate's conductor", "gate conductor", "route form", "gate's own conductor"):
        assert stale not in text
    assert "mechanically" in text and "parent" in text
    assert "out-of-scope" in text and "blocking" in text
