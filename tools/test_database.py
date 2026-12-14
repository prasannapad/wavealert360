import argparse
import contextlib
import ipaddress
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import time
import urllib.request
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4


def checked(command, *, capture=False, env=None):
    try:
        return subprocess.run(command, check=True, text=True, capture_output=capture, env=env).stdout
    except subprocess.CalledProcessError as error:
        if capture and error.stderr:
            print(error.stderr, file=sys.stderr)
        raise


def az(*arguments):
    executable = shutil.which("az")
    if not executable:
        raise RuntimeError("Azure CLI is required for disposable Azure SQL verification.")
    environment = {**os.environ, "AZURE_CORE_ENABLE_BROKER_ON_WINDOWS": "false"}
    return json.loads(
        checked(
            [executable, *arguments, "--only-show-errors", "--output", "json"],
            capture=True,
            env=environment,
        )
        or "null"
    )


def owned_database(name):
    if not re.fullmatch(r"wa360_test_[0-9a-f]{24}", name):
        raise ValueError("Refusing to use a database not owned by this disposable test run.")
    return name


@contextlib.contextmanager
def database(environment_path: Path | None, *, container=False):
    name = owned_database("wa360_test_" + uuid4().hex[:24])
    if container:
        import mssql_python

        executable = shutil.which("docker")
        if not executable:
            raise RuntimeError("Docker is required for --database-container.")
        password = secrets.token_urlsafe(32) + "aA1!"
        container_name = "wa360-sql-" + uuid4().hex
        environment = {**os.environ, "MSSQL_SA_PASSWORD": password}
        try:
            checked(
                [
                    executable,
                    "run",
                    "--detach",
                    "--rm",
                    "--name",
                    container_name,
                    "--env",
                    "ACCEPT_EULA=Y",
                    "--env",
                    "MSSQL_SA_PASSWORD",
                    "--publish",
                    "127.0.0.1::1433",
                    "mcr.microsoft.com/mssql/server:2022-latest",
                ],
                capture=True,
                env=environment,
            )
            mapping = checked([executable, "port", container_name, "1433/tcp"], capture=True).strip()
            port = int(mapping.rsplit(":", 1)[1])
            base = f"Server=127.0.0.1,{port};UID=sa;PWD={password};Encrypt=yes;TrustServerCertificate=yes;"
            deadline = time.monotonic() + 180
            while True:
                try:
                    connection = mssql_python.connect(base + "Database=master;", autocommit=True)
                    break
                except mssql_python.Error:
                    if time.monotonic() >= deadline:
                        raise RuntimeError("Disposable SQL Server did not become ready.") from None
                    time.sleep(2)
            try:
                connection.cursor().execute(f"CREATE DATABASE [{name}]")
            finally:
                connection.close()
            yield {
                "WAVEALERT_TEST_SQL_DATABASE": name,
                "WAVEALERT_TEST_SQL_CONNECTION": base + f"Database={name};",
            }
        finally:
            checked([executable, "rm", "--force", container_name], capture=True)
        return
    if environment_path is None:
        raise ValueError("Supply --environment for Azure SQL or --database-container for local SQL.")
    configuration = json.loads(environment_path.read_text(encoding="utf-8-sig"))
    account = az("account", "show")
    if account["id"] != configuration["subscriptionId"]:
        raise RuntimeError("Select the configured Azure subscription before verification.")
    with urllib.request.urlopen("https://api.ipify.org?format=json", timeout=20) as response:
        address = str(ipaddress.ip_address(json.load(response)["ip"]))
    rule_name = "WaveAlertTests-" + uuid4().hex
    common = ["--resource-group", configuration["resourceGroup"], "--server", configuration["sqlServer"]]
    leases = Path(__file__).resolve().parents[1] / ".test-results" / "sql-leases"
    leases.mkdir(parents=True, exist_ok=True)
    lease_file = leases / (name + ".json")
    lease = {
        "database": name,
        "server": configuration["sqlServer"],
        "resourceGroup": configuration["resourceGroup"],
        "firewallRule": rule_name,
        "startedAt": datetime.now(UTC).isoformat(),
        "cleanedUp": False,
    }
    lease_file.write_text(json.dumps(lease, indent=2), encoding="utf-8")
    try:
        az(
            "sql",
            "server",
            "firewall-rule",
            "create",
            *common,
            "--name",
            rule_name,
            "--start-ip-address",
            address,
            "--end-ip-address",
            address,
        )
        az(
            "sql",
            "db",
            "create",
            *common,
            "--name",
            name,
            "--edition",
            "Basic",
            "--service-objective",
            "Basic",
            "--max-size",
            "2GB",
        )
        yield {
            "WAVEALERT_TEST_SQL_DATABASE": name,
            "WAVEALERT_TEST_SQL_SERVER": configuration["sqlServer"] + ".database.windows.net",
        }
    finally:
        try:
            if az("sql", "db", "list", *common, "--query", f"[?name=='{owned_database(name)}'].name"):
                az("sql", "db", "delete", *common, "--name", owned_database(name), "--yes")
        finally:
            az("sql", "server", "firewall-rule", "delete", *common, "--name", rule_name)
        lease["cleanedUp"] = True
        lease_file.write_text(json.dumps(lease, indent=2), encoding="utf-8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--environment", type=Path)
    parser.add_argument("--database-container", action="store_true")
    arguments = parser.parse_args()
    with database(arguments.environment, container=arguments.database_container) as variables:
        environment = {**os.environ, "AZURE_CORE_ENABLE_BROKER_ON_WINDOWS": "false", **variables}
        checked(
            [os.sys.executable, "-m", "pytest", "-m", "integration", "tests", "--tb=short", "-x"],
            env=environment,
        )
