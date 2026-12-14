import argparse
import hashlib
import json
import os
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from importlib.metadata import version
from pathlib import Path
from uuid import UUID

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from tools.test_database import database  # noqa: E402

RESULTS = ROOT / ".test-results"
PUBLIC_CONFIGURATION = "https://white-ground-08fa0b51e.6.azurestaticapps.net/config.json"


def executable(name):
    found = shutil.which(name)
    if not found:
        raise RuntimeError(f"Required verification tool is missing: {name}")
    return found


def stage(name, command, *, cwd=ROOT, environment=None, results=None):
    print(f"\n== {name} ==", flush=True)
    started = time.monotonic()
    try:
        subprocess.run(command, cwd=cwd, env=environment, check=True)
    except subprocess.CalledProcessError as error:
        if results is not None:
            results.append(
                {
                    "name": name,
                    "seconds": round(time.monotonic() - started, 2),
                    "passed": False,
                    "exitCode": error.returncode,
                }
            )
        raise
    if results is not None:
        results.append({"name": name, "seconds": round(time.monotonic() - started, 2), "passed": True})


def coverage(path):
    document = json.loads(path.read_text(encoding="utf-8"))
    if not document["files"]:
        raise RuntimeError("Backend coverage contains no application modules.")
    summary = {}
    for name, file in document["files"].items():
        counts = file["summary"]
        lines = 100 * counts["covered_lines"] / counts["num_statements"] if counts["num_statements"] else 100
        branches = (
            100 * counts["covered_branches"] / counts["num_branches"] if counts["num_branches"] else 100
        )
        summary[name] = {"lines": round(lines, 2), "branches": round(branches, 2)}
        if lines < 95 or branches < 95:
            raise RuntimeError(
                f"Coverage below 95% for {name}: lines={lines:.2f}%, branches={branches:.2f}%."
            )
    expected = {"function_app.py"} | {
        path.relative_to(ROOT / "backend").as_posix()
        for path in (ROOT / "backend" / "wavealert").rglob("*.py")
    }
    missing = expected - {name.replace("\\", "/") for name in document["files"]}
    if missing:
        raise RuntimeError(f"Application modules missing from backend coverage: {sorted(missing)}")
    return summary


def frontend_coverage(path):
    document = json.loads(path.read_text(encoding="utf-8"))
    files = {name: counts for name, counts in document.items() if name != "total"}
    if not files:
        raise RuntimeError("Frontend coverage contains no application modules.")
    for name, file in files.items():
        for metric in ("lines", "branches", "functions", "statements"):
            counts = file[metric]
            percent = counts["covered"] / counts["total"] * 100 if counts["total"] else 100
            if percent < 95:
                raise RuntimeError(f"Frontend coverage below 95% for {name}: {metric}={percent:.2f}%.")
    expected = {
        path.resolve()
        for path in (ROOT / "portal" / "src").rglob("*")
        if path.suffix in {".ts", ".tsx"} and not path.name.endswith(".d.ts")
    }
    missing = expected - {Path(name).resolve() for name in files}
    if missing:
        raise RuntimeError(f"Application modules missing from frontend coverage: {sorted(map(str, missing))}")
    return document["total"]


def runtime_versions():
    for line in (ROOT / "backend" / "constraints.txt").read_text(encoding="utf-8").splitlines():
        name, expected = line.split("==")
        installed = version(name)
        if installed != expected:
            raise RuntimeError(
                f"Untested runtime dependency {name}=={installed}; expected {expected}. "
                "Restore backend/requirements-dev.txt before verification."
            )


def prepare_configuration(environment_path, public_configuration):
    if environment_path:
        metadata = json.loads(environment_path.read_text(encoding="utf-8-sig"))
        value = {
            "tenantId": metadata["tenantId"],
            "clientId": metadata["portalClientId"],
            "apiClientId": metadata["apiClientId"],
            "apiUrl": metadata["apiUrl"],
        }
    else:
        if not public_configuration.startswith("https://"):
            raise ValueError("Public configuration must be fetched over HTTPS.")
        with urllib.request.urlopen(public_configuration, timeout=30) as response:
            value = json.load(response)
    for name in ("tenantId", "clientId", "apiClientId"):
        UUID(value[name])
    if not value["apiUrl"].startswith("https://"):
        raise ValueError("Candidate deployment API URL must use HTTPS.")
    destination = ROOT / "portal" / "public" / "config.json"
    destination.write_text(json.dumps(value, indent=2) + "\n", encoding="utf-8")


def candidate_hash():
    paths = []
    excluded = {
        ".venv",
        "node_modules",
        ".python_packages",
        ".deploy",
        "__pycache__",
        ".pytest_cache",
        ".ruff_cache",
        "playwright-report",
        "test-results",
        ".vitest",
        ".test-results",
    }
    for base in ("backend", "portal", "tools", "infra", ".github"):
        directory = ROOT / base
        for current, directories, filenames in os.walk(directory):
            directories[:] = [name for name in directories if name not in excluded]
            for name in [*directories, *filenames]:
                if (Path(current) / name).is_symlink():
                    raise RuntimeError("Symlinked release inputs cannot be fingerprinted safely.")
            for name in filenames:
                path = Path(current) / name
                if name not in {"local.settings.json", ".coverage"} and path.suffix not in {".log", ".pyc"}:
                    paths.append(path)
    paths.extend(ROOT / name for name in ("AGENTS.md", ".gitignore") if (ROOT / name).is_file())
    digest = hashlib.sha256()
    for path in sorted(paths):
        digest.update(path.relative_to(ROOT).as_posix().encode())
        digest.update(b"\0")
        digest.update(hashlib.sha256(path.read_bytes()).digest())
    return digest.hexdigest()


def inspect_candidate():
    dist = ROOT / "portal" / "dist"
    if not (dist / "index.html").is_file() or not (dist / "config.json").is_file():
        raise RuntimeError("Candidate production portal build is incomplete.")
    forbidden = (
        b"isolated-test-key",
        b"/__test__/",
        b"wavealert360.invalid",
        b"11111111-1111-4111-8111-111111111111",
        b"22222222-2222-4222-8222-222222222222",
        b"33333333-3333-4333-8333-333333333333",
    )
    for path in dist.rglob("*"):
        if path.is_file() and any(value in path.read_bytes() for value in forbidden):
            raise RuntimeError(f"Test fixture leaked into production artifact: {path.name}")
    excluded = (ROOT / "backend" / ".funcignore").read_text(encoding="utf-8").splitlines()
    if "tests/" not in excluded or "tools/" not in excluded:
        raise RuntimeError("Backend package must exclude test servers and administration tools.")


@contextmanager
def api_server(environment):
    with socket.socket() as reservation:
        reservation.bind(("127.0.0.1", 0))
        port = reservation.getsockname()[1]
    control = secrets.token_urlsafe(32)
    environment = {
        **environment,
        "WAVEALERT_TEST_API_PORT": str(port),
        "WAVEALERT_TEST_API_URL": f"http://127.0.0.1:{port}",
        "WAVEALERT_TEST_CONTROL_TOKEN": control,
    }
    with (RESULTS / "test-api.log").open("w", encoding="utf-8") as log:
        process = subprocess.Popen(
            [sys.executable, str(ROOT / "backend" / "tests" / "http_server.py")],
            cwd=ROOT / "backend",
            env=environment,
            stdout=log,
            stderr=subprocess.STDOUT,
        )
        try:
            deadline = time.monotonic() + 90
            while True:
                if process.poll() is not None:
                    raise RuntimeError("Isolated test API exited; inspect .test-results/test-api.log.")
                try:
                    request = urllib.request.Request(
                        environment["WAVEALERT_TEST_API_URL"] + "/__test__/ready",
                        headers={"X-Test-Control": control},
                    )
                    with urllib.request.urlopen(request, timeout=3) as response:
                        if json.load(response).get("database") != environment["WAVEALERT_TEST_SQL_DATABASE"]:
                            raise RuntimeError("Test API is not using this run's disposable database.")
                    break
                except (OSError, TimeoutError):
                    if time.monotonic() >= deadline:
                        raise RuntimeError("Isolated test API readiness timed out.") from None
                    time.sleep(0.5)
            yield environment
        finally:
            process.terminate()
            try:
                process.wait(timeout=15)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=10)


def verify(environment_path=None, *, container=False, public_configuration=PUBLIC_CONFIGURATION):
    RESULTS.mkdir(exist_ok=True)
    report_path = RESULTS / "release.json"
    report = {"passed": False, "startedAt": datetime.now(UTC).isoformat(), "stages": []}
    report_path.write_text(json.dumps(report), encoding="utf-8")
    environment = {**os.environ, "AZURE_CORE_ENABLE_BROKER_ON_WINDOWS": "false", "PYTHONUTF8": "1"}
    environment.pop("PORTAL_URL", None)
    environment.pop("PORTAL_TEST_BUILT", None)
    npm = executable("npm")
    backend = ROOT / "backend"
    portal = ROOT / "portal"

    def run(name, command, *, cwd=ROOT, env=environment):
        stage(name, command, cwd=cwd, environment=env, results=report["stages"])

    try:
        runtime_versions()
        run(
            "Python lint",
            [
                sys.executable,
                "-m",
                "ruff",
                "check",
                "--config",
                str(backend / "pyproject.toml"),
                "backend",
                "tools",
            ],
        )
        run(
            "Python format",
            [
                sys.executable,
                "-m",
                "ruff",
                "format",
                "--check",
                "--config",
                str(backend / "pyproject.toml"),
                "backend",
                "tools",
            ],
        )
        run(
            "Backend unit tests",
            [
                sys.executable,
                "-m",
                "pytest",
                "-m",
                "not integration",
                "--tb=short",
                "-x",
                "--cov=wavealert",
                "--cov=function_app",
                "--cov-branch",
                f"--cov-report=json:{RESULTS / 'backend-coverage.json'}",
                f"--cov-report=xml:{RESULTS / 'backend-coverage.xml'}",
                f"--cov-report=html:{RESULTS / 'backend-coverage'}",
                f"--junitxml={RESULTS / 'backend-unit.xml'}",
            ],
            cwd=backend,
        )
        report["backendCoverage"] = coverage(RESULTS / "backend-coverage.json")
        with tempfile.TemporaryDirectory(prefix="wa360-runtime-wheels-") as wheels:
            run(
                "Locked Linux/Python 3.12 runtime availability",
                [
                    sys.executable,
                    "-m",
                    "pip",
                    "download",
                    "--quiet",
                    "--only-binary=:all:",
                    "--platform",
                    "manylinux_2_28_x86_64",
                    "--platform",
                    "manylinux2014_x86_64",
                    "--python-version",
                    "312",
                    "--implementation",
                    "cp",
                    "--abi",
                    "cp312",
                    "--dest",
                    wheels,
                    "-r",
                    str(backend / "requirements.txt"),
                ],
            )
        prepare_configuration(environment_path, public_configuration)
        run("Portal typecheck", [npm, "run", "check"], cwd=portal)
        run("Portal test typecheck", [npm, "run", "check:tests"], cwd=portal)
        run("Portal typecheck and production build", [npm, "run", "build"], cwd=portal)
        inspect_candidate()
        run("Frontend unit tests and coverage", [npm, "run", "test:unit"], cwd=portal)
        report["frontendCoverage"] = frontend_coverage(
            RESULTS / "frontend-coverage" / "coverage-summary.json"
        )
        candidate = candidate_hash()
        with database(environment_path, container=container) as sql_environment:
            test_environment = {**environment, **sql_environment}
            run(
                "Real SQL integration tests",
                [
                    sys.executable,
                    "-m",
                    "pytest",
                    "-m",
                    "integration",
                    "--tb=short",
                    "-x",
                    f"--junitxml={RESULTS / 'sql-integration.xml'}",
                ],
                cwd=backend,
                env=test_environment,
            )
            with api_server(test_environment) as browser_environment:
                run("Browser UI regressions", [npm, "test"], cwd=portal, env=browser_environment)
                run(
                    "Compiled real API/SQL E2E and Microsoft sign-in",
                    [
                        npm,
                        "run",
                        "test:e2e",
                    ],
                    cwd=portal,
                    env={**browser_environment, "PORTAL_TEST_BUILT": "1"},
                )
        inspect_candidate()
        if candidate_hash() != candidate:
            raise RuntimeError("Candidate files changed during verification; rerun the full gate.")
        report.update(
            passed=True, candidateSha256=candidate_hash(), completedAt=datetime.now(UTC).isoformat()
        )
    except Exception as error:
        report["error"] = str(error)
        raise
    finally:
        report_path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(f"\nAll release checks passed. Report: {report_path}", flush=True)
    return report


def assert_candidate():
    report = json.loads((RESULTS / "release.json").read_text(encoding="utf-8"))
    if report.get("passed") is not True or report.get("candidateSha256") != candidate_hash():
        raise RuntimeError("No matching successful verification exists for the current candidate.")
    if datetime.now(UTC) - datetime.fromisoformat(report["completedAt"]) > timedelta(hours=1):
        raise RuntimeError("Candidate verification is over an hour old; rerun the full gate.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Mandatory WaveAlert360 predeployment verification.")
    parser.add_argument("--environment", type=Path)
    parser.add_argument("--database-container", action="store_true")
    parser.add_argument("--public-config-url", default=PUBLIC_CONFIGURATION)
    parser.add_argument("--assert-candidate", action="store_true")
    arguments = parser.parse_args()
    if arguments.assert_candidate:
        assert_candidate()
    else:
        verify(
            arguments.environment,
            container=arguments.database_container,
            public_configuration=arguments.public_config_url,
        )
