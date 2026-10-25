"""The ordinary pytest entry removes inherited live-workflow bindings."""
import os
import pathlib
import subprocess
import sys

REPO = pathlib.Path(__file__).resolve().parent.parent
POLLUTED = {"CONSTELLATION_BOUND": "d1.g1", "CONSTELLATION_FILLS": "d1.g1:implement",
            "CONSTELLATION_SESSION": "live", "PI_SESSION_FILE": "/tmp/live.jsonl",
            "PYTHONPATH": "/nonexistent/other-engine"}


def _pytest(env):
    return subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider",
         "tests/probe_isolation_entry.py"],
        cwd=REPO, env=env, capture_output=True, text=True)


def test_pytest_entry_scrubs_contaminated_environment():
    result = _pytest({**os.environ, **POLLUTED})
    assert result.returncode == 0, result.stdout + result.stderr


def test_probe_detects_contamination_without_the_scrub(tmp_path):
    # the probe is meaningful: run outside this repo's conftest it fails
    probe = tmp_path / "probe.py"
    probe.write_text((REPO / "tests/probe_isolation_entry.py").read_text())
    result = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", str(probe)],
        cwd=tmp_path, env={**os.environ, **POLLUTED}, capture_output=True, text=True)
    assert result.returncode != 0
