import base64
import hashlib
import json
import os
import re
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

import jwt
import mssql_python
import pyodbc
from azure.identity import AzureCliCredential
from cryptography.hazmat.primitives.asymmetric import rsa

from tools.migrate import apply_migrations, grant_runtime_permissions
from wavealert import auth, nws, service

DIRECTORY = "11111111-1111-4111-8111-111111111111"
SPA_CLIENT = "22222222-2222-4222-8222-222222222222"
API_CLIENT = "33333333-3333-4333-8333-333333333333"
ADMIN_OBJECT = "44444444-4444-4444-8444-444444444444"
OPERATOR_OBJECT = "55555555-5555-4555-8555-555555555555"
PRIVATE_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
PUBLIC_KEY = jwt.PyJWK.from_dict(
    {**json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(PRIVATE_KEY.public_key())), "kid": "isolated-test-key"}
)


class CachedCredential:
    def __init__(self):
        self.credential = AzureCliCredential()
        self.token = None

    def get_token(self, *scopes, **kwargs):
        if self.token is None or self.token.expires_on < datetime.now(UTC).timestamp() + 300:
            self.token = self.credential.get_token(*scopes, **kwargs)
        return self.token


credential = CachedCredential()


def connect():
    name = os.environ.get("WAVEALERT_TEST_SQL_DATABASE", "")
    if not re.fullmatch(r"wa360_test_[0-9a-f]{24}", name):
        raise RuntimeError("Real SQL tests require a guarded, disposable wa360_test_ database.")
    connection_string = os.environ.get("WAVEALERT_TEST_SQL_CONNECTION")
    if connection_string:
        if not re.search(rf"(?:^|;)Database={re.escape(name)};", connection_string, re.I):
            raise RuntimeError("Disposable SQL connection/database mismatch.")
        connection = mssql_python.connect(connection_string)
    else:
        connection = mssql_python.connect(
            f"Server={os.environ['WAVEALERT_TEST_SQL_SERVER']};Database={name};"
            "Encrypt=yes;TrustServerCertificate=no;",
            token_provider=credential,
        )
    cursor = connection.cursor()
    cursor.execute("SELECT DB_NAME()")
    if cursor.fetchone()[0] != name:
        connection.close()
        raise RuntimeError("SQL server selected an unexpected database.")
    return connection


class Cursor:
    def __init__(self, cursor):
        self.cursor = cursor

    def execute(self, sql, *parameters):
        if len(parameters) == 1 and isinstance(parameters[0], tuple):
            parameters = parameters[0]
        try:
            self.cursor.execute(sql, tuple(parameters)) if parameters else self.cursor.execute(sql)
        except mssql_python.IntegrityError as error:
            raise pyodbc.IntegrityError(error.sqlstate, f"{error} ({error.native_error})") from error
        return self

    def __getattr__(self, name):
        return getattr(self.cursor, name)


@contextmanager
def transaction(*, runtime=True):
    connection = connect()
    try:
        cursor = Cursor(connection.cursor())
        if runtime:
            cursor.execute("EXECUTE AS USER = 'wa360_test_runtime'")
        yield cursor
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()


def migrate():
    with transaction(runtime=False) as cursor:
        apply_migrations(cursor)
        cursor.execute(
            "IF DATABASE_PRINCIPAL_ID('wa360_test_runtime') IS NULL "
            "CREATE USER wa360_test_runtime WITHOUT LOGIN"
        )
        grant_runtime_permissions(cursor, "wa360_test_runtime")


def reset():
    with transaction(runtime=False) as cursor:
        for table in (
            "AuditEvents",
            "DeviceCredentials",
            "DeviceWarningControl",
            "DeviceAssignments",
            "DeviceState",
            "Devices",
            "Policies",
            "NwsRuns",
            "SiteState",
            "AccessAssignments",
            "Users",
            "Sites",
            "Tenants",
        ):
            cursor.execute(f"DELETE dbo.[{table}]")
        admin_id, operator_id, tenant_id, site_id = (str(uuid4()) for _ in range(4))
        for user_id, object_id, name, role in (
            (admin_id, ADMIN_OBJECT, "E2E Admin", "PlatformAdmin"),
            (operator_id, OPERATOR_OBJECT, "E2E Operator", "Operator"),
        ):
            cursor.execute(
                "INSERT dbo.Users(UserId,ObjectId,DisplayName,Role) VALUES(?,?,?,?)",
                user_id,
                object_id,
                name,
                role,
            )
        cursor.execute("INSERT dbo.Tenants(TenantId,Name) VALUES(?,?)", tenant_id, "E2E Coast")
        cursor.execute(
            "INSERT dbo.Sites(SiteId,TenantId,Name,Latitude,Longitude) VALUES(?,?,?,?,?)",
            site_id,
            tenant_id,
            "E2E Beach",
            36.0,
            -122.0,
        )
        cursor.execute("INSERT dbo.SiteState(SiteId) VALUES(?)", site_id)
        cursor.execute(
            "INSERT dbo.AccessAssignments(AccessId,UserId,TenantId,SiteId) VALUES(?,?,?,?)",
            str(uuid4()),
            operator_id,
            tenant_id,
            site_id,
        )
    return {"tenantId": tenant_id, "siteId": site_id, "adminId": admin_id, "operatorId": operator_id}


def token(role="admin", *, audience=API_CLIENT, **overrides):
    now = datetime.now(UTC)
    operator = role == "operator"
    claims = {
        "aud": audience,
        "iss": f"https://login.microsoftonline.com/{DIRECTORY}/v2.0",
        "tid": DIRECTORY,
        "oid": OPERATOR_OBJECT if operator else ADMIN_OBJECT,
        "sub": OPERATOR_OBJECT if operator else ADMIN_OBJECT,
        "iat": now,
        "nbf": now - timedelta(seconds=5),
        "exp": now + timedelta(hours=1),
        "scp": "access_as_user",
        "name": "E2E Operator" if operator else "E2E Admin",
        "preferred_username": f"{role}@wavealert360.invalid",
        "ver": "2.0",
        **overrides,
    }
    return jwt.encode(claims, PRIVATE_KEY, algorithm="RS256", headers={"kid": "isolated-test-key"})


def session(api_url, role):
    if role not in ("admin", "operator"):
        raise ValueError("Unknown synthetic role.")
    object_id = OPERATOR_OBJECT if role == "operator" else ADMIN_OBJECT
    client_info = (
        base64.urlsafe_b64encode(json.dumps({"uid": object_id, "utid": DIRECTORY}).encode())
        .decode()
        .rstrip("=")
    )
    return {
        "configuration": {
            "tenantId": DIRECTORY,
            "clientId": SPA_CLIENT,
            "apiClientId": API_CLIENT,
            "apiUrl": api_url,
        },
        "account": {
            "homeAccountId": f"{object_id}.{DIRECTORY}",
            "localAccountId": object_id,
            "environment": "login.windows.net",
            "tenantId": DIRECTORY,
            "username": f"{role}@wavealert360.invalid",
            "name": "E2E Operator" if role == "operator" else "E2E Admin",
        },
        "idToken": token(role, audience=SPA_CLIENT),
        "accessToken": token(role),
        "clientInfo": client_info,
    }


def install():
    os.environ["ENTRA_TENANT_ID"] = DIRECTORY
    os.environ["ENTRA_API_CLIENT_ID"] = API_CLIENT
    os.environ["PORTAL_URL"] = "http://localhost:4280"
    auth.transaction = transaction
    service.transaction = transaction
    nws.transaction = transaction
    auth.jwks = lambda: SimpleNamespace(get_signing_key_from_jwt=lambda _: PUBLIC_KEY)
    service.credential = SimpleNamespace(get_token=lambda *_: SimpleNamespace(token="isolated-graph-fixture"))

    def graph_invitation(url, *, json, **_):
        if url != "https://graph.microsoft.com/v1.0/invitations":
            raise RuntimeError("Unexpected external request in isolated tests.")
        result = {"invitedUser": {"id": str(uuid4())}, "status": "PendingAcceptance"}
        return SimpleNamespace(status_code=201, json=lambda: result)

    service.requests.post = graph_invitation


def credential_hash(secret):
    return hashlib.sha256(secret.encode()).hexdigest()
