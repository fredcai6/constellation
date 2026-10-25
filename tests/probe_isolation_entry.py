"""Run only when named explicitly by test_isolated_entry.py: reports what a
test body inherits at the real pytest entry."""
import os


def test_inherited_workflow_env_is_gone():
    for name in ("CONSTELLATION_BOUND", "CONSTELLATION_FILLS", "CONSTELLATION_SESSION",
                 "PI_SESSION_FILE", "PYTHONPATH"):
        assert name not in os.environ, name
