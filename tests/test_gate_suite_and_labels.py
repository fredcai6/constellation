"""A gate runs the whole suite beside its proof, and a later cut's tree names its gates by their ids."""
from engine import cli

FORM = {"fields": [{"id": "proof", "kind": "check"}, {"id": "suite", "kind": "check"}]}


def _palette(tmp_path, test="python3 -m pytest -q"):
    (tmp_path / "constellation.toml").write_text(f'[commands]\ntest = "{test}"\n' if test else "")
    return tmp_path


def test_suite_runs_beside_a_narrower_proof(tmp_path):
    """A proof naming the gate's own tests gets the whole suite added after it."""
    root = _palette(tmp_path)
    got = cli._suite_order(FORM, {"proof": "palette:test tests/test_new.py"}, root)
    assert got == {"suite": "palette:test"}


def test_a_written_out_suite_command_on_some_tests_counts_too(tmp_path):
    """A proof that spells out the palette's command on some tests gets the whole suite."""
    root = _palette(tmp_path)
    got = cli._suite_order(FORM, {"proof": "python3 -m pytest -q tests/test_new.py -k lane"}, root)
    assert got == {"suite": "palette:test"}


def test_extra_flags_before_the_tests_still_count(tmp_path):
    """A proof that runs the suite's runner with flags of its own gets the whole suite."""
    root = _palette(tmp_path)
    got = cli._suite_order(FORM, {"proof": "python3 -m pytest -p no:ws_pytest -q tests/a.py"}, root)
    assert got == {"suite": "palette:test"}


def test_another_program_is_not_the_suites_runner(tmp_path):
    """The same interpreter running another module is not the project's suite."""
    root = _palette(tmp_path)
    assert cli._suite_order(FORM, {"proof": "python3 -m mypy src"}, root) == {}


def test_no_second_run_when_the_proof_is_the_suite(tmp_path):
    """A proof that already is the suite is not run twice."""
    root = _palette(tmp_path)
    assert cli._suite_order(FORM, {"proof": "palette:test"}, root) == {}


def test_no_suite_without_a_palette_test(tmp_path):
    """A repository whose palette names no `test` has no suite to run."""
    root = _palette(tmp_path, test="")
    assert cli._suite_order(FORM, {"proof": "palette:test tests/x.py"}, root) == {}


def test_a_proof_outside_the_palette_adds_nothing(tmp_path):
    """A proof that runs its own command says nothing about the project's suite."""
    root = _palette(tmp_path)
    assert cli._suite_order(FORM, {"proof": "test -f canary.txt"}, root) == {}


def test_only_forms_that_carry_the_check(tmp_path):
    """A form without a `suite` check field never gets one."""
    root = _palette(tmp_path)
    form = {"fields": [{"id": "proof", "kind": "check"}]}
    assert cli._suite_order(form, {"proof": "palette:test tests/x.py"}, root) == {}


def test_a_later_cuts_tree_labels_name_the_minted_ids():
    """Position labels in a later cut's call-tree become the ids the gates get."""
    gate = {"purpose": "x", "call-tree": "load  THIS GATE (g1)\nexport  THIS GATE (g2)\nold  landed"}
    got = cli._relabel_tree(gate, 3)["call-tree"]
    assert "THIS GATE (g3)" in got and "THIS GATE (g4)" in got and "(g1)" not in got


def test_the_first_cuts_labels_stay():
    """A cut numbered from g1 keeps its labels as written."""
    gate = {"call-tree": "a  THIS GATE (g1)"}
    assert cli._relabel_tree(gate, 1) == gate


def test_a_broken_board_renders_a_message_not_a_traceback(tmp_path):
    """A board edited into invalid TOML still renders, saying what is wrong."""
    board = tmp_path / "UNDERSTAND.toml"
    board.write_text('[[question]]\nid = "q1"\nstatus = "open"\nstatus = "answered"\n')
    got = cli._board_state(str(board))
    assert "not valid TOML" in got["prose"]["broken"] and got["tree"] == []


def test_trace_reads_a_closed_runs_archive(tmp_path, monkeypatch, capsys):
    """A run swept to the archive at close is still traced under its own id."""
    from engine import journal
    monkeypatch.chdir(tmp_path)
    journal.append("archive.r9", "closed")
    assert cli.cmd_trace(["r9"]) == 0
    out = capsys.readouterr().out
    assert "r9" in out and "archive" not in out and "closed" in out
