"""The bench's plan check and role table: what a script holds a plan to, and
which model and harness fill a role.

See: bench/slices.py, bench/roles.py
"""
from bench import roles, slices

CLAUSES = ["S1", "S2", "S3", "S4"]
PLAN = """# Plan
## Needs
- **S2** needs S1
- S4 needs S1, S3

## Slices
- **Slice 1** (S1, S2): a finished run carries counts.
- Slice 2 (S3, S4): a finished run carries a descriptor.
"""


def test_a_plan_is_read_through_markdown_dressing():
    plan = slices.parse(PLAN)
    assert plan["needs"] == {"S2": ["S1"], "S4": ["S1", "S3"]}
    assert plan["slices"] == [(1, ["S1", "S2"], "a finished run carries counts."),
                              (2, ["S3", "S4"], "a finished run carries a descriptor.")]


def test_a_plan_that_follows_the_rules_has_no_problems():
    assert slices.problems(CLAUSES, slices.parse(PLAN)) == []


def _said(plan_text):
    return " ".join(slices.problems(CLAUSES, slices.parse(plan_text)))


def test_a_clause_in_no_slice_two_slices_or_unknown_is_named():
    said = _said("Slice 1 (S1, S2): a.\nSlice 2 (S2, S3, S9): b.\n")
    assert "S4 is in no slice" in said
    assert "S2 is in slice 1 and in slice 2" in said
    assert "S9, which is not a clause" in said


def test_a_clause_that_needs_a_later_slice_is_named():
    said = _said("S1 needs S3\nSlice 1 (S1, S2): a.\nSlice 2 (S3, S4): b.\n")
    assert "S1 is in slice 1 but needs S3, which is in slice 2" in said


def test_clauses_that_need_each_other_may_share_a_slice():
    assert _said("S1 needs S2\nS2 needs S1\nSlice 1 (S1, S2, S3, S4): a.\n") == ""


def test_a_slice_must_say_what_can_be_checked_and_be_numbered_in_order():
    said = _said("Slice 2 (S1, S2):\nSlice 1 (S3, S4): b.\n")
    assert "Slice 2 does not say what can be checked" in said
    assert "Number them 1, 2, 3" in said


def test_no_slice_lines_is_one_problem_that_shows_the_form():
    assert _said("The whole change is one piece of work.") .startswith("PLAN.md has no slice lines")


def test_a_role_table_reads_like_a_palette(tmp_path):
    f = tmp_path / "roles.toml"
    f.write_text('[models]\nheavy = "gpt-6-sol"\n[roles]\nplanner = "heavy"\nimplementer = "qwen4-high"\n')
    assert roles.load(f) == {"planner": "gpt-6-sol", "implementer": "qwen4-high"}
    assert roles.load("") == {}


def test_a_listed_role_runs_on_its_models_harness_and_the_rest_on_the_runs_own():
    table = {"planner": "gpt-6-sol", "implementer": "qwen4-high", "reviewer": "claude-sonnet-5"}
    assert roles.resolve(table, "planner", "pi", "qwen4-high") == ("codex", "gpt-6-sol")
    assert roles.resolve(table, "implementer", "codex", "gpt-6-luna") == ("pi", "qwen4-high")
    assert roles.resolve(table, "reviewer", "pi", "qwen4-high") == ("claude", "claude-sonnet-5")
    assert roles.resolve(table, "spec-writer", "local", "qwen-27b") == ("local", "qwen-27b")
