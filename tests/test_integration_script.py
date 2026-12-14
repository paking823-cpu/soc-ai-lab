"""The Wazuh integration script, run as a real subprocess with two Pythons."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from conftest import ROOT, fixture_path

SCRIPT = ROOT / "integration" / "custom-ai-triage.py"
WRAPPER = ROOT / "integration" / "custom-ai-triage"
SYSTEM_PYTHON = "/usr/bin/python3"

PYTHONS = [pytest.param(sys.executable, id="venv-python")]
if Path(SYSTEM_PYTHON).exists():
    PYTHONS.append(pytest.param(SYSTEM_PYTHON, id="system-python3"))


def make_spool(tmp_path: Path) -> Path:
    spool = tmp_path / "spool"
    for name in ("tmp", "incoming", "processing", "done", "failed"):
        (spool / name).mkdir(parents=True)
    return spool


def run(cmd: list[str], spool: Path) -> subprocess.CompletedProcess:
    env = dict(os.environ, SOC_AI_SPOOL_DIR=str(spool))
    return subprocess.run(cmd, capture_output=True, text=True, env=env, timeout=30)


def test_system_python_is_old_enough_to_matter():
    """Proves we really test on the Mac's Python 3.9 (if present)."""
    if not Path(SYSTEM_PYTHON).exists():
        pytest.skip("no /usr/bin/python3 here")
    out = subprocess.run([SYSTEM_PYTHON, "-c", "import sys;print(sys.version_info[:2])"], capture_output=True, text=True)
    assert out.stdout.strip() in ("(3, 9)", "(3, 10)", "(3, 11)", "(3, 12)", "(3, 13)", "(3, 14)")


@pytest.mark.parametrize("python", PYTHONS)
def test_good_alert_is_spooled(tmp_path, python):
    spool = make_spool(tmp_path)
    alert_file = fixture_path("win_4625_bruteforce.json")
    result = run([python, str(SCRIPT), str(alert_file), "ignored-api-key", "ignored-hook-url"], spool)
    assert result.returncode == 0, result.stderr
    files = list((spool / "incoming").iterdir())
    assert len(files) == 1
    assert files[0].name.endswith(".json")
    assert "1765358140.100042" in files[0].name
    assert json.loads(files[0].read_text()) == json.loads(alert_file.read_text())
    assert list((spool / "tmp").iterdir()) == []
    # Never prints alert content.
    assert result.stdout == ""
    assert "administrator" not in result.stderr


@pytest.mark.parametrize("python", PYTHONS)
def test_bad_json_is_rejected(tmp_path, python):
    spool = make_spool(tmp_path)
    bad = tmp_path / "bad.alert"
    bad.write_text('{"rule": {"id": "SECRET-CONTENT"')
    result = run([python, str(SCRIPT), str(bad)], spool)
    assert result.returncode != 0
    assert list((spool / "incoming").iterdir()) == []
    assert list((spool / "tmp").iterdir()) == []
    assert "SECRET-CONTENT" not in result.stderr + result.stdout
    assert len(result.stderr.strip().splitlines()) == 1


@pytest.mark.parametrize("python", PYTHONS)
def test_json_array_is_rejected(tmp_path, python):
    spool = make_spool(tmp_path)
    bad = tmp_path / "array.alert"
    bad.write_text("[1, 2, 3]")
    result = run([python, str(SCRIPT), str(bad)], spool)
    assert result.returncode != 0
    assert list((spool / "incoming").iterdir()) == []


@pytest.mark.parametrize("python", PYTHONS)
def test_missing_spool_dir_fails_without_content(tmp_path, python):
    result = run([python, str(SCRIPT), str(fixture_path("sshd_bruteforce.json"))], tmp_path / "nope")
    assert result.returncode != 0
    assert "oracle" not in result.stderr


def test_alert_without_id_uses_hash(tmp_path):
    spool = make_spool(tmp_path)
    alert = tmp_path / "noid.alert"
    alert.write_text('{"rule": {"id": "1"}}')
    result = run([sys.executable, str(SCRIPT), str(alert)], spool)
    assert result.returncode == 0
    (name,) = [p.name for p in (spool / "incoming").iterdir()]
    assert len(name.split("-")[1]) == 16  # sha256 prefix


def test_shell_wrapper_passes_args(tmp_path):
    spool = make_spool(tmp_path)
    result = run(["/bin/sh", str(WRAPPER), str(fixture_path("sshd_bruteforce.json")), "x", "y"], spool)
    assert result.returncode == 0, result.stderr
    assert len(list((spool / "incoming").iterdir())) == 1


def test_no_missing_argument_crash(tmp_path):
    result = run([sys.executable, str(SCRIPT)], make_spool(tmp_path))
    assert result.returncode == 2
