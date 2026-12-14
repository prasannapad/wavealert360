import json
import os
import shutil
import subprocess
import sys
import venv
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import Mock

import pytest

from tools import verify
from tools.test_database import owned_database


@pytest.mark.parametrize(
    "name", ["wavealert360", "master", "wa360_test_", "wa360_test_../../production", "wa360_test_" + "A" * 24]
)
def test_disposable_sql_rejects_non_owned_database_names(name):
    with pytest.raises(ValueError):
        owned_database(name)


def test_low_branch_coverage_blocks_release_even_with_high_line_coverage(tmp_path):
    report = tmp_path / "coverage.json"
    report.write_text(
        json.dumps(
            {
                "files": {
                    "app.py": {
                        "summary": {
                            "covered_lines": 99,
                            "num_statements": 100,
                            "covered_branches": 94,
                            "num_branches": 100,
                        }
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(RuntimeError, match="Coverage below"):
        verify.coverage(report)


def test_frontend_coverage_fails_if_any_required_metric_is_below_threshold(tmp_path):
    report = tmp_path / "frontend.json"
    metrics = {
        name: {"covered": 100, "total": 100, "pct": 100}
        for name in ("lines", "branches", "functions", "statements")
    }
    for metric in metrics:
        counts = {name: dict(value) for name, value in metrics.items()}
        counts[metric]["covered"] = 94
        report.write_text(json.dumps({"total": counts, "main.ts": counts}), encoding="utf-8")
        with pytest.raises(RuntimeError, match="Frontend coverage below"):
            verify.frontend_coverage(report)


def test_stale_installed_runtime_dependencies_fail_before_remote_build(monkeypatch):
    monkeypatch.setattr(verify, "version", lambda _: "0.0.0")
    with pytest.raises(RuntimeError, match="Untested runtime dependency"):
        verify.runtime_versions()


def test_candidate_fingerprint_covers_non_code_assets_and_ignores_test_outputs(monkeypatch, tmp_path):
    monkeypatch.setattr(verify, "ROOT", tmp_path)
    assets = tmp_path / "portal" / "dist"
    assets.mkdir(parents=True)
    font = assets / "font.woff2"
    font.write_bytes(b"first font")
    first = verify.candidate_hash()
    font.write_bytes(b"changed font")
    assert verify.candidate_hash() != first
    expected = verify.candidate_hash()
    outputs = tmp_path / "portal" / "test-results"
    outputs.mkdir()
    (outputs / "diagnostic.json").write_text("{}", encoding="utf-8")
    assert verify.candidate_hash() == expected


def test_failed_check_stops_before_sql_provisioning(monkeypatch, tmp_path):
    provision = Mock()
    monkeypatch.setattr(verify, "RESULTS", tmp_path)
    monkeypatch.setattr(verify, "database", provision)
    monkeypatch.setattr(verify, "executable", lambda _: "npm")
    monkeypatch.setattr(
        verify.subprocess, "run", Mock(side_effect=subprocess.CalledProcessError(1, ["failing-check"]))
    )
    with pytest.raises(subprocess.CalledProcessError):
        verify.verify()
    provision.assert_not_called()
    result = json.loads((tmp_path / "release.json").read_text())
    assert result["passed"] is False
    assert result["stages"] == [
        {
            "name": "Python lint",
            "seconds": result["stages"][0]["seconds"],
            "passed": False,
            "exitCode": 1,
        }
    ]


def test_changed_failed_or_stale_candidate_cannot_be_published(monkeypatch, tmp_path):
    monkeypatch.setattr(verify, "RESULTS", tmp_path)
    monkeypatch.setattr(verify, "candidate_hash", lambda: "current")
    report = tmp_path / "release.json"
    for passed, fingerprint, completed in (
        (False, "current", datetime.now(UTC)),
        (True, "old", datetime.now(UTC)),
        (True, "current", datetime.now(UTC) - timedelta(hours=2)),
    ):
        report.write_text(
            json.dumps(
                {
                    "passed": passed,
                    "candidateSha256": fingerprint,
                    "completedAt": completed.isoformat(),
                }
            ),
            encoding="utf-8",
        )
        with pytest.raises(RuntimeError):
            verify.assert_candidate()
    report.write_text(
        json.dumps(
            {
                "passed": True,
                "candidateSha256": "current",
                "completedAt": datetime.now(UTC).isoformat(),
            }
        ),
        encoding="utf-8",
    )
    verify.assert_candidate()


def test_real_publish_script_refuses_failed_gate_before_any_cloud_command(tmp_path):
    root = Path(__file__).resolve().parents[2]
    script = tmp_path / "infra" / "publish.ps1"
    script.parent.mkdir()
    shutil.copyfile(root / "infra" / "publish.ps1", script)
    metadata = tmp_path / ".azure"
    metadata.mkdir()
    (metadata / "dev.json").write_text(json.dumps({"apiUrl": "https://not-called.invalid"}), encoding="utf-8")
    tools = tmp_path / "tools"
    tools.mkdir()
    marker = tmp_path / "gate-attempted"
    (tools / "verify.py").write_text(
        f"from pathlib import Path\nPath({str(marker)!r}).touch()\nraise SystemExit(73)\n",
        encoding="utf-8",
    )
    interpreter = tmp_path / "backend" / ".venv"
    if sys.platform == "win32":
        venv.EnvBuilder(with_pip=False).create(interpreter)
    else:
        binary = interpreter / "Scripts" / "python.exe"
        binary.parent.mkdir(parents=True)
        binary.symlink_to(sys.executable)
    stubs = tmp_path / "stubs"
    stubs.mkdir()
    cloud_marker = tmp_path / "cloud-command-attempted"
    if sys.platform == "win32":
        (stubs / "az.cmd").write_text(f'@echo off\r\necho forbidden>"{cloud_marker}"\r\nexit /b 99\r\n')
    else:
        az = stubs / "az"
        az.write_text(f"#!/bin/sh\ntouch '{cloud_marker}'\nexit 99\n", encoding="utf-8")
        az.chmod(0o700)
    shell = shutil.which("pwsh") or shutil.which("powershell")
    assert shell, "PowerShell is required to exercise the real deployment guard."
    result = subprocess.run(
        [shell, "-NoProfile", "-NonInteractive", "-File", str(script)],
        env={**os.environ, "PATH": str(stubs) + os.pathsep + os.environ["PATH"]},
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert marker.exists(), result.stderr
    assert result.returncode != 0
    assert "Release verification failed" in result.stderr
    assert not cloud_marker.exists()
