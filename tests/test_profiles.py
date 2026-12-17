"""Model profiles: one table says how much work to hand each model, and
`spine profile` reads it for a model id, a role or a tier.

See: profiles.toml
"""
import pytest

from engine import cli, install, profiles

ROWS = [{"name": "family", "match": ["*haiku*"], "work-package-hours": 2},
        {"name": "one model", "match": ["claude-haiku-9*"], "work-package-hours": 6}]


def test_a_model_id_matches_with_or_without_a_provider_prefix():
    for model in ("claude-haiku-4-5-20251001", "anthropic/claude-haiku-4-5"):
        row, pattern = profiles.lookup(model, ROWS)
        assert (row["name"], pattern) == ("family", "*haiku*")


def test_the_more_specific_pattern_wins_whatever_the_file_order():
    for rows in (ROWS, ROWS[::-1]):
        assert profiles.lookup("claude-haiku-9", rows)[0]["name"] == "one model"


def test_a_model_no_row_matches_has_no_profile():
    assert profiles.lookup("local", ROWS) == (None, "")


def test_every_shipped_tier_and_the_named_builders_have_a_work_package_size():
    palette = cli._palette(profiles.PATH.parent)
    models = list(palette["models"].values())
    models += ["qwen4-high", "claude-haiku-4-5", "openai-codex/gpt-6-luna",
               "claude-sonnet-5-5", "claude-opus-5-5", "gpt-6-terra"]
    for model in models:
        row, _ = profiles.lookup(model)
        assert row is not None, model
        assert row["work-package-hours"] > 0


def test_the_weaker_builders_get_the_smaller_package():
    small = profiles.lookup("gpt-6-luna")[0]["work-package-hours"]
    large = profiles.lookup("claude-sonnet-5")[0]["work-package-hours"]
    assert small < large


def _palette(tmp_path, monkeypatch):
    (tmp_path / "constellation.toml").write_text(
        '[models]\nlight = "claude-haiku-4-5"\nstandard = "claude-sonnet-5"\n'
        '[roles]\nimplementer = "light"\n')
    monkeypatch.chdir(tmp_path)


def test_profile_resolves_a_role_and_a_tier_through_the_palette(tmp_path, monkeypatch, capsys):
    _palette(tmp_path, monkeypatch)
    want = {"implementer": profiles.lookup("claude-haiku-4-5")[0]["work-package-hours"],
            "standard": profiles.lookup("claude-sonnet-5")[0]["work-package-hours"]}
    for asked, hours in want.items():
        assert cli.main(["profile", asked, "work-package-hours"]) == 0
        assert capsys.readouterr().out.strip() == str(hours)


def test_profile_prints_the_model_it_resolved_and_the_row_it_matched(tmp_path, monkeypatch, capsys):
    _palette(tmp_path, monkeypatch)
    cli.main(["profile", "implementer"])
    out = capsys.readouterr().out
    assert "claude-haiku-4-5 (from implementer)" in out
    assert "work-package-hours" in out


def test_profile_refuses_a_model_with_no_row_and_names_the_file(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    with pytest.raises(SystemExit) as refused:
        cli.main(["profile", "some-new-model"])
    assert "some-new-model" in str(refused.value)
    assert "profiles.toml" in str(refused.value)


def test_profile_refuses_a_field_the_row_lacks(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    with pytest.raises(SystemExit) as refused:
        cli.main(["profile", "claude-sonnet-5", "nope"])
    assert "work-package-hours" in str(refused.value)


def test_install_carries_the_table(tmp_path):
    dest = tmp_path / "dest"
    install.install(dest)
    assert (dest / "profiles.toml").read_bytes() == profiles.PATH.read_bytes()


def test_usage_names_the_verb():
    assert "spine profile <model>" in cli.USAGE
