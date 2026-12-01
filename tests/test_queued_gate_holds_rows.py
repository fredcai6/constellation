"""A row a queued gate is cut to settle stays open past an earlier gate's claim.

An obligation worded for the whole issue is built toward by several gates.
The planner names the gate that finishes it in that gate's `settles`, and the
adjudication draft reads the queue: an earlier gate's `satisfied` on such a
row drafts as `open`, so accepting the draft as it stands keeps the later
gates queued.
"""

from engine import cli


def _state(done=()):
    steps = [
        {"id": "g1", "segment": "execute", "dispatches": "run-a-gate", "child": "r1.g1",
         "prefill": {"purpose": "steps 0-2"}},
        {"id": "g1-adjudicate", "segment": "execute", "child": "r1.g1"},
        {"id": "g2", "segment": "execute", "dispatches": "run-a-gate", "child": "r1.g2",
         "prefill": {"purpose": "steps 3-4", "settles": "o4"}},
        {"id": "g2-adjudicate", "segment": "execute", "child": "r1.g2"},
        {"id": "g3", "segment": "execute", "dispatches": "run-a-gate", "child": "r1.g3",
         "prefill": {"purpose": "step A", "settles": "o1, o3"}},
        {"id": "g3-adjudicate", "segment": "execute", "child": "r1.g3"},
    ]
    return {"steps": steps, "done": {d: True for d in done}}


def test_rows_a_later_queued_gate_settles_are_held():
    st = _state(done=("g1",))
    held = cli._held_by_queued_gates(st, st["steps"][1])
    assert held == {"o4": "g2", "o1": "g3", "o3": "g3"}


def test_a_gates_own_rows_and_a_landed_gates_rows_are_not_held():
    st = _state(done=("g1", "g1-adjudicate", "g2"))
    assert cli._held_by_queued_gates(st, st["steps"][3]) == {"o1": "g3", "o3": "g3"}


def test_a_satisfied_claim_on_a_held_row_drafts_as_open_naming_the_gate():
    row = {"obligation": "o1", "disposition": "satisfied", "root": "ls step*.py"}
    drafted = cli._claim_against_queue(row, {"o1": "g3"})
    assert drafted["disposition"].startswith("open:")
    assert "g3" in drafted["disposition"]
    assert drafted["root"] == "ls step*.py"


def test_a_claim_no_queued_gate_holds_drafts_as_the_gate_wrote_it():
    row = {"obligation": "o2", "disposition": "satisfied", "root": "test -x run"}
    assert cli._claim_against_queue(row, {"o1": "g3"}) == row
    still_open = {"obligation": "o1", "disposition": "open: steps 3 to A unbuilt"}
    assert cli._claim_against_queue(still_open, {"o1": "g3"}) == still_open


def test_a_cut_that_names_no_settles_holds_nothing():
    st = _state()
    for s in st["steps"]:
        s.get("prefill", {}).pop("settles", None)
    assert cli._held_by_queued_gates(st, st["steps"][1]) == {}
