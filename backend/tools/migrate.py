import argparse
import hashlib
import json
import os
import re
import sys
from pathlib import Path
from uuid import UUID, uuid4

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tools.admin_db import transaction  # noqa: E402


def apply_migrations(cursor, directory: Path | None = None):
    cursor.execute("""
        IF OBJECT_ID('dbo.SchemaMigrations') IS NULL
        CREATE TABLE dbo.SchemaMigrations(
            Name varchar(200) PRIMARY KEY,
            Sha256 char(64) NOT NULL,
            AppliedAt datetime2 NOT NULL DEFAULT SYSUTCDATETIME()
        )
    """)
    directory = directory or Path(__file__).resolve().parents[1] / "sql"
    for path in sorted(directory.glob("*.sql")):
        sql = path.read_text(encoding="utf-8")
        digest = hashlib.sha256(sql.encode()).hexdigest()
        cursor.execute("SELECT Sha256 FROM dbo.SchemaMigrations WHERE Name=?", (path.name,))
        existing = cursor.fetchone()
        if existing:
            if existing[0] != digest:
                raise RuntimeError(f"Applied migration changed: {path.name}")
            continue
        for batch in re.split(r"^\s*GO\s*$", sql, flags=re.MULTILINE | re.IGNORECASE):
            if batch.strip():
                cursor.execute(batch)
        cursor.execute("INSERT dbo.SchemaMigrations(Name,Sha256) VALUES(?,?)", (path.name, digest))
        print(f"Staged migration {path.name}")


def grant_runtime_permissions(cursor, sql_name: str):
    if not re.fullmatch(r"[a-zA-Z0-9_-]{1,100}", sql_name):
        raise ValueError("Invalid runtime SQL user name.")
    cursor.execute("""
        IF NOT EXISTS(SELECT 1 FROM sys.database_principals WHERE name='wavealert_runtime')
            CREATE ROLE wavealert_runtime
    """)
    permissions = {
        "Tenants": "SELECT,INSERT",
        "Sites": "SELECT,INSERT",
        "Users": "SELECT,INSERT,UPDATE",
        "AccessAssignments": "SELECT,INSERT,DELETE",
        "Devices": "SELECT,INSERT,UPDATE",
        "DeviceAssignments": "SELECT,INSERT,UPDATE",
        "DeviceCredentials": "SELECT,INSERT,UPDATE",
        "DeviceState": "SELECT,INSERT,UPDATE",
        "DeviceWarningControl": "SELECT,INSERT,UPDATE",
        "Policies": "SELECT,INSERT,UPDATE",
        "SiteState": "SELECT,INSERT,UPDATE",
        "NwsRuns": "SELECT,INSERT,UPDATE,DELETE",
        "AuditEvents": "SELECT,INSERT",
    }
    for table, grants in permissions.items():
        cursor.execute(f"GRANT {grants} ON OBJECT::dbo.[{table}] TO wavealert_runtime")
    cursor.execute("GRANT UPDATE ON OBJECT::dbo.UnitNumbers TO wavealert_runtime")
    cursor.execute(
        f"""IF NOT EXISTS(
            SELECT 1 FROM sys.database_role_members
            WHERE role_principal_id=DATABASE_PRINCIPAL_ID('wavealert_runtime')
            AND member_principal_id=DATABASE_PRINCIPAL_ID('{sql_name}')
        ) ALTER ROLE wavealert_runtime ADD MEMBER [{sql_name}]"""
    )


def migrate(environment: dict):
    os.environ["SQL_SERVER"] = environment["sqlServer"] + ".database.windows.net"
    os.environ["SQL_DATABASE"] = environment["database"]
    with transaction() as cursor:
        apply_migrations(cursor)
        object_id = str(UUID(environment["adminObjectId"]))
        cursor.execute("SELECT UserId FROM dbo.Users WHERE ObjectId=?", (object_id,))
        if cursor.fetchone() is None:
            cursor.execute(
                "INSERT dbo.Users(UserId,ObjectId,DisplayName,Role) VALUES(?,?,?,'PlatformAdmin')",
                (str(uuid4()), object_id, "WaveAlert360 platform administrator"),
            )
        principal = str(UUID(environment["functionPrincipalId"]))
        function_name = environment["functionApp"]
        if not re.fullmatch(r"[a-zA-Z0-9-]{1,60}", function_name):
            raise ValueError("Invalid Function App name in deployment metadata.")
        sql_name = function_name + "_runtime"
        # WITH OBJECT_ID avoids granting the runtime broad Graph directory-read permissions.
        cursor.execute(
            f"""IF NOT EXISTS(SELECT 1 FROM sys.database_principals WHERE name='{sql_name}')
                CREATE USER [{sql_name}] FROM EXTERNAL PROVIDER WITH OBJECT_ID='{principal}'"""
        )
        grant_runtime_permissions(cursor, sql_name)
    print("Schema, bootstrap administrator and least-privilege runtime grants are ready.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--environment", required=True, type=Path)
    args = parser.parse_args()
    migrate(json.loads(args.environment.read_text(encoding="utf-8-sig")))
