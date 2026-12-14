import json
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import azure.functions as func
import jwt
import mssql_python
import pyodbc
import pytest
import requests

import function_app
from tests import sql_support as sql
from tools.migrate import apply_migrations
from wavealert import auth, nws, service
from wavealert.errors import ApiError

pytestmark = pytest.mark.integration


@pytest.fixture(scope="module", autouse=True)
def application():
    sql.migrate()
    with pytest.MonkeyPatch.context() as patch:
        for module, attribute in (
            (auth, "transaction"),
            (auth, "jwks"),
            (service, "transaction"),
            (service, "credential"),
            (nws, "transaction"),
        ):
            patch.setattr(module, attribute, getattr(module, attribute))
        patch.setattr(service.requests, "post", service.requests.post)
        patch.setattr(function_app, "transaction", sql.transaction)
        for name in ("ENTRA_TENANT_ID", "ENTRA_API_CLIENT_ID", "PORTAL_URL"):
            patch.setenv(name, "")
        sql.install()
        yield


@pytest.fixture(autouse=True)
def data():
    return sql.reset()


def request(method, path, body=None, *, role="admin", bearer=None, params=None):
    headers = {"Authorization": "Bearer " + (sql.token(role) if bearer is None else bearer)}
    response = function_app.portal_api(
        func.HttpRequest(
            method,
            "http://localhost/api/v1/" + path,
            headers=headers,
            route_params={"path": path},
            params=params or {},
            body=json.dumps(body).encode() if body is not None else b"",
        )
    )
    return response.status_code, json.loads(response.get_body())


def ok(method, path, body=None, **kwargs):
    status, result = request(method, path, body, **kwargs)
    assert 200 <= status < 300, result
    return result


def scalar(query, *parameters):
    with sql.transaction(runtime=False) as cursor:
        cursor.execute(query, *parameters)
        return cursor.fetchone()[0]


def device():
    return ok("POST", "devices", {"factoryMac": "02:00:00:00:00:01", "manufacturerSerial": "SIMULATED"})


def test_real_signed_authentication_and_sql_roles(data):
    assert ok("GET", "me")["role"] == "PlatformAdmin"
    assert ok("GET", "me", role="operator")["memberships"] == [
        {"tenantId": data["tenantId"], "siteId": data["siteId"]}
    ]
    assert request("GET", "me", bearer="")[0] == 401
    assert request("GET", "me", bearer=sql.token(audience=sql.SPA_CLIENT))[0] == 401
    for claims in ({"scp": ["access_as_user"]}, {"oid": 123}, {"tid": str(uuid4())}):
        assert request("GET", "me", bearer=sql.token(**claims))[0] == 401
    assert request("GET", "me", bearer=sql.token(oid=str(uuid4())))[0] == 403
    forged = jwt.encode({"oid": sql.ADMIN_OBJECT}, "untrusted-key-untrusted-key-untrusted", algorithm="HS256")
    assert request("GET", "me", bearer=forged)[0] == 401
    assert (
        request("GET", "me", bearer=sql.token("operator", roles=["PlatformAdmin"]))[1]["role"] == "Operator"
    )
    ok("POST", f"users/{data['operatorId']}/disable", {})
    assert request("GET", "me", role="operator")[0] == 403


def test_tenant_site_scope_and_optimistic_policy(data):
    tenant = ok("POST", "tenants", {"name": "Other Coast"})
    other_site = ok(
        "POST",
        "sites",
        {
            "tenantId": tenant["tenantId"],
            "name": "Other Beach",
            "latitude": 10,
            "longitude": 20,
        },
    )
    assert len(ok("GET", "tenants")) == 2
    assert len(ok("GET", "sites", role="operator")) == 1
    assert len(ok("GET", "tenants", role="operator")) == 1
    assert ok("GET", "sites", role="operator", params={"tenantId": tenant["tenantId"]}) == []
    assert request("GET", f"sites/{other_site['siteId']}/policy", role="operator")[0] == 404
    path = f"sites/{data['siteId']}/policy"
    assert ok("GET", path)["version"] == 0
    assert ok("PUT", path, {"expectedVersion": 0, "document": {"mode": "draft"}})["version"] == 1
    assert request("PUT", path, {"expectedVersion": 0, "document": {}})[0] == 409
    assert ok("PUT", path, {"expectedVersion": 1, "document": {}})["version"] == 2
    assert request("PUT", path, {"expectedVersion": 2, "document": {}}, role="operator")[0] == 403
    assert ok("GET", path, role="operator")["status"] == "DRAFT"
    assert scalar("SELECT COUNT(*) FROM dbo.AuditEvents WHERE Action='POLICY_DRAFT_SAVED'") == 2


def test_inventory_assignment_credentials_and_safe_checkin(data):
    unit = device()
    unit_id = unit["deviceId"]
    path = f"devices/{unit_id}"
    assert ok("GET", "devices", role="operator") == []
    assert request("POST", "devices", {"factoryMac": "02:00:00:00:00:01"})[0] == 409
    assert scalar("SELECT COUNT(*) FROM dbo.Devices") == 1
    assert (
        ok(
            "PUT", path + "/assignment", {"expectedVersion": 1, "siteId": data["siteId"], "position": "North"}
        )["version"]
        == 2
    )
    assert request("PUT", path + "/assignment", {"expectedVersion": 1, "siteId": data["siteId"]})[0] == 409
    assert len(ok("GET", "devices", role="operator")) == 1
    assert len(ok("GET", path + "/history")) == 1
    assert request("GET", path + "/history", role="operator")[0] == 403
    credentials = ok("POST", path + "/credentials", {})
    secret = credentials["credential"]
    assert scalar(
        "SELECT SecretHash FROM dbo.DeviceCredentials WHERE RevokedAt IS NULL"
    ) == sql.credential_hash(secret.split(".")[1])
    payload = {
        "bootId": str(uuid4()),
        "firmwareVersion": "SIMULATED",
        "reportedMode": "BENCH_TEST",
        "appliedVersion": 2,
        "outputs": {"red": True, "yellow": False, "green": False},
        "faults": ["SIMULATED_FAULT"],
    }
    result = service.device_check_in("Bearer " + secret, payload)
    assert result["desiredState"]["outputs"] == {"red": False, "yellow": False, "green": False}
    assert result["desiredState"]["warning"] is None
    assert result["siteId"] == data["siteId"]
    assert ok("GET", "devices")[0]["connectivity"] == "ONLINE"
    assert (
        ok("POST", path + "/acknowledgements", {"reason": "Inspected simulated unit"}, role="operator")[
            "hardwareFaultCleared"
        ]
        is False
    )
    assert "SIMULATED_FAULT" in scalar("SELECT FaultsJson FROM dbo.DeviceState")
    for action in ("tests", "overrides"):
        assert request("POST", path + "/" + action, {}, role="operator")[0] == 409
    second = ok("POST", path + "/credentials", {})
    assert second["credential"] != secret
    with pytest.raises(ApiError) as rejected:
        service.device_check_in("Bearer " + secret, payload)
    assert rejected.value.status == 401
    assert scalar("SELECT COUNT(*) FROM dbo.DeviceCredentials WHERE RevokedAt IS NULL") == 1
    ok("DELETE", path + "/credentials")
    with pytest.raises(ApiError) as rejected:
        service.device_check_in("Bearer " + second["credential"], payload)
    assert rejected.value.status == 401
    ok("PUT", path + "/assignment", {"expectedVersion": 2, "siteId": None})
    assert scalar("SELECT COUNT(*) FROM dbo.DeviceAssignments WHERE EndedAt IS NULL") == 0
    assert ok("GET", "devices", role="operator") == []
    serialized = json.dumps(ok("GET", "audit"))
    assert secret not in serialized and sql.credential_hash(secret.split(".")[1]) not in serialized


def test_access_grants_revocation_role_changes_and_invitation(data):
    payload = {
        "objectId": str(uuid4()),
        "displayName": "Synthetic operator",
        "role": "Operator",
        "tenantId": data["tenantId"],
        "siteId": data["siteId"],
    }
    grant = ok("POST", "access", payload)
    ok("POST", "access", payload)
    assert scalar("SELECT COUNT(*) FROM dbo.AccessAssignments WHERE UserId=?", grant["userId"]) == 1
    grant_row = next(row for row in ok("GET", "access") if row["userId"].lower() == grant["userId"])
    ok("DELETE", "access/" + grant_row["accessId"])
    assert scalar("SELECT COUNT(*) FROM dbo.AccessAssignments WHERE UserId=?", grant["userId"]) == 0
    promoted = {key: value for key, value in payload.items() if key not in ("tenantId", "siteId")}
    promoted["role"] = "PlatformAdmin"
    ok("POST", "access", promoted)
    assert scalar("SELECT Role FROM dbo.Users WHERE UserId=?", grant["userId"]) == "PlatformAdmin"
    assert request("POST", f"users/{data['adminId']}/disable", {})[0] == 409
    assert request("GET", "access", role="operator")[0] == 403
    invited = ok(
        "POST",
        "access/invite",
        {
            "email": "not-delivered@example.invalid",
            "displayName": "Fixture invite",
            "role": "Operator",
            "tenantId": data["tenantId"],
        },
    )
    assert invited["invitationStatus"] == "PendingAcceptance"
    assert scalar("SELECT COUNT(*) FROM dbo.Users WHERE UserId=?", invited["userId"]) == 1


def test_runtime_permissions_protect_audit_and_schema():
    ok("POST", "tenants", {"name": "Creates immutable audit"})
    for query in (
        "DELETE dbo.AuditEvents",
        "UPDATE dbo.AuditEvents SET Action='FORGED'",
        "DROP TABLE dbo.AuditEvents",
        "DELETE dbo.Tenants",
        "ALTER TABLE dbo.Sites ADD Forbidden int",
    ):
        with pytest.raises(mssql_python.Error), sql.transaction() as cursor:
            cursor.execute(query)
    assert scalar("SELECT COUNT(*) FROM dbo.AuditEvents") == 1


def test_software_override_scope_expiry_assignment_and_physical_guard(data):
    unit = device()
    root = f"devices/{unit['deviceId']}"
    control = root + "/warning-control"
    assert request("GET", control, role="operator")[0] == 404
    ok("PUT", root + "/assignment", {"expectedVersion": 1, "siteId": data["siteId"]})
    payload = {
        "expectedVersion": 0,
        "expectedDeviceVersion": 2,
        "color": "RED",
        "reason": "Synthetic strong currents",
        "expiresAt": (datetime.now(UTC) + timedelta(hours=1)).isoformat(),
    }
    saved = ok("PUT", control, payload, role="operator")
    assert saved["mode"] == "OPERATOR" and saved["override"]["color"] == "RED"
    assert saved["override"]["operator"] == "E2E Operator"
    assert saved["automaticColor"] is None and saved["hardwareControlEnabled"] is False
    assert request("PUT", control, payload)[0] == 409
    for changed, expected_status, code in (
        ({"color": "BLUE"}, 422, "VALIDATION_FAILED"),
        ({"expiresAt": "2000-01-01T00:00:00Z"}, 400, "INVALID_EXPIRY"),
        ({"reason": ""}, 422, "VALIDATION_FAILED"),
    ):
        status, error = request("PUT", control, {**payload, "expectedVersion": 1, **changed})
        assert status == expected_status and error["error"]["code"] == code
    assert ok("GET", control)["version"] == 1
    credential = ok("POST", root + "/credentials", {})["credential"]
    result = service.device_check_in(
        "Bearer " + credential,
        {
            "bootId": str(uuid4()),
            "firmwareVersion": "SIMULATED",
            "reportedMode": "BENCH_TEST",
            "outputs": {"red": False, "yellow": True, "green": False},
        },
    )
    assert result["desiredState"]["outputs"] == {"red": False, "yellow": False, "green": False}
    assert result["desiredState"]["warning"] is None
    reported = json.loads(ok("GET", "devices")[0]["outputsJson"])
    assert reported == {"red": False, "yellow": True, "green": False}
    with sql.transaction(runtime=False) as cursor:
        cursor.execute("UPDATE dbo.DeviceWarningControl SET ExpiresAt=DATEADD(second,-1,SYSUTCDATETIME())")
    assert ok("GET", control)["mode"] == "EXPIRED"
    updated = ok("PUT", control, {**payload, "expectedVersion": 1})
    assert updated["version"] == 2
    ended = ok("DELETE", control, {"expectedVersion": 2, "expectedDeviceVersion": 2}, role="operator")
    assert ended["mode"] == "AUTOMATIC" and ended["override"] is None
    ok("PUT", control, {**payload, "expectedVersion": 3})
    ok("PUT", root + "/assignment", {"expectedVersion": 2, "siteId": data["siteId"], "position": "Moved"})
    assert ok("GET", control)["mode"] == "ASSIGNMENT_CHANGED"
    assert request("PUT", control, {**payload, "expectedVersion": 4})[0] == 409
    audit = ok("GET", "audit")
    entries = [row for row in audit if row["action"].startswith("SOFTWARE_OVERRIDE_")]
    assert len(entries) == 4
    assert all(json.loads(row["detailsJson"])["hardwareCommandSent"] is False for row in entries)
    with sql.transaction(runtime=False) as cursor:
        cursor.execute("DELETE dbo.AccessAssignments WHERE UserId=?", data["operatorId"])
    assert request("GET", control, role="operator")[0] == 404
    assert (
        request("DELETE", control, {"expectedVersion": 4, "expectedDeviceVersion": 3}, role="operator")[0]
        == 404
    )


def test_concurrent_software_overrides_do_not_silently_overwrite(data):
    unit = device()
    root = f"devices/{unit['deviceId']}"
    ok("PUT", root + "/assignment", {"expectedVersion": 1, "siteId": data["siteId"]})
    payload = {
        "expectedVersion": 0,
        "expectedDeviceVersion": 2,
        "color": "RED",
        "reason": "Concurrent synthetic request",
        "expiresAt": (datetime.now(UTC) + timedelta(hours=1)).isoformat(),
    }
    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(
            executor.map(
                lambda color: request("PUT", root + "/warning-control", {**payload, "color": color})[0],
                ["RED", "YELLOW"],
            )
        )
    assert sorted(results) == [200, 409]
    assert scalar("SELECT COUNT(*) FROM dbo.DeviceWarningControl") == 1
    assert scalar("SELECT COUNT(*) FROM dbo.AuditEvents WHERE Action='SOFTWARE_OVERRIDE_SAVED'") == 1


@pytest.mark.parametrize(
    "kind",
    [
        "cross_tenant",
        "half_assignment",
        "invalid_json",
        "active_policy",
        "green_decision",
        "credential_unique",
        "assignment_unique",
    ],
)
def test_real_relational_constraints(data, kind):
    unit = device()
    if kind == "cross_tenant":
        other = ok("POST", "tenants", {"name": "Other"})
        query, parameters = (
            "INSERT dbo.AccessAssignments(AccessId,UserId,TenantId,SiteId) VALUES(?,?,?,?)",
            (str(uuid4()), data["operatorId"], other["tenantId"], data["siteId"]),
        )
    elif kind == "half_assignment":
        query, parameters = "UPDATE dbo.Devices SET TenantId=?", (data["tenantId"],)
    elif kind == "invalid_json":
        query, parameters = "UPDATE dbo.DeviceState SET OutputsJson='not json'", ()
    elif kind == "active_policy":
        query, parameters = (
            "INSERT dbo.Policies(SiteId,Version,Status,DocumentJson) VALUES(?,1,'ACTIVE','{}')",
            (data["siteId"],),
        )
    elif kind == "green_decision":
        query, parameters = "UPDATE dbo.SiteState SET WarningDecision='GREEN'", ()
    elif kind == "credential_unique":
        ok("POST", f"devices/{unit['deviceId']}/credentials", {})
        query, parameters = (
            "INSERT dbo.DeviceCredentials(CredentialId,DeviceId,SecretHash) VALUES(?,?,?)",
            (str(uuid4()), unit["deviceId"], "0" * 64),
        )
    else:
        ok("PUT", f"devices/{unit['deviceId']}/assignment", {"expectedVersion": 1, "siteId": data["siteId"]})
        query, parameters = (
            "INSERT dbo.DeviceAssignments(AssignmentId,DeviceId,TenantId,SiteId,Position,ActorId) VALUES(?,?,?,?,?,?)",
            (str(uuid4()), unit["deviceId"], data["tenantId"], data["siteId"], "", data["adminId"]),
        )
    with pytest.raises(pyodbc.IntegrityError), sql.transaction(runtime=False) as cursor:
        cursor.execute(query, *parameters)


def test_transaction_rolls_back_all_writes():
    with pytest.raises(RuntimeError), sql.transaction() as cursor:
        cursor.execute("INSERT dbo.Tenants(TenantId,Name) VALUES(?,?)", str(uuid4()), "Rolled back")
        raise RuntimeError("deliberate transaction failure")
    assert scalar("SELECT COUNT(*) FROM dbo.Tenants WHERE Name='Rolled back'") == 0


def test_migration_replay_and_checksum_protection(tmp_path):
    with sql.transaction(runtime=False) as cursor:
        apply_migrations(cursor)
    assert scalar("SELECT COUNT(*) FROM dbo.SchemaMigrations") == 2
    (tmp_path / "001_initial.sql").write_text("-- tampered", encoding="utf-8")
    with (
        pytest.raises(RuntimeError, match="Applied migration changed"),
        sql.transaction(runtime=False) as cursor,
    ):
        apply_migrations(cursor, tmp_path)


def test_concurrent_assignments_have_one_winner(data):
    unit = device()
    payload = {"expectedVersion": 1, "siteId": data["siteId"], "position": "Concurrent"}
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(
            pool.map(lambda _: request("PUT", f"devices/{unit['deviceId']}/assignment", payload)[0], range(2))
        )
    assert sorted(results) == [200, 409]
    assert scalar("SELECT COUNT(*) FROM dbo.DeviceAssignments WHERE EndedAt IS NULL") == 1


def test_nws_order_duplicates_failures_and_retention(data, monkeypatch):
    monkeypatch.setenv("NWS_USER_AGENT", "WaveAlert360 deterministic test")
    monkeypatch.setenv("BLOB_ACCOUNT_URL", "https://not-called.invalid")
    response = Mock()
    response.__enter__ = Mock(return_value=response)
    response.__exit__ = Mock(return_value=False)
    response.iter_content.return_value = [b'{"type":"FeatureCollection","features":[]}']
    monkeypatch.setattr(nws.requests, "get", Mock(return_value=response))
    blob = Mock()
    blob.__enter__ = Mock(return_value=blob)
    blob.__exit__ = Mock(return_value=False)
    monkeypatch.setattr(nws, "BlobServiceClient", Mock(return_value=blob))
    scheduled = datetime.now(UTC).replace(microsecond=0)
    nws.process_site(data["siteId"], scheduled)
    first_success = scalar("SELECT LastSuccessAt FROM dbo.SiteState")
    assert scalar("SELECT SourceStatus FROM dbo.SiteState") == "OK"
    assert scalar("SELECT WarningDecision FROM dbo.SiteState") == "REVIEW_REQUIRED"
    nws.process_site(data["siteId"], scheduled)
    assert scalar("SELECT COUNT(*) FROM dbo.NwsRuns") == 1
    monkeypatch.setattr(nws.requests, "get", Mock(side_effect=requests.Timeout("fixture timeout")))
    nws.process_site(data["siteId"], scheduled - timedelta(minutes=1))
    assert scalar("SELECT SourceStatus FROM dbo.SiteState") == "OK"
    nws.process_site(data["siteId"], scheduled + timedelta(minutes=1))
    assert scalar("SELECT SourceStatus FROM dbo.SiteState") == "ERROR"
    assert scalar("SELECT LastSuccessAt FROM dbo.SiteState") == first_success
    assert ok("GET", "sites")[0]["sourceFreshness"] == "STALE_OR_UNAVAILABLE"
    monkeypatch.setattr(nws.requests, "get", Mock(return_value=response))
    nws.process_site(data["siteId"], scheduled - timedelta(minutes=2))
    assert scalar("SELECT SourceStatus FROM dbo.SiteState") == "ERROR"
    assert scalar("SELECT LastSuccessAt FROM dbo.SiteState") == first_success
    blob.get_blob_client.return_value.upload_blob.side_effect = RuntimeError("Fixture storage failure")
    with pytest.raises(RuntimeError, match="Fixture storage failure"):
        nws.process_site(data["siteId"], scheduled + timedelta(minutes=2))
    assert scalar("SELECT ErrorCode FROM dbo.SiteState") == "EVIDENCE_STORAGE_FAILURE"
    assert scalar("SELECT LastSuccessAt FROM dbo.SiteState") == first_success
    with sql.transaction(runtime=False) as cursor:
        cursor.execute("UPDATE dbo.NwsRuns SET CompletedAt=DATEADD(day,-31,SYSUTCDATETIME())")
    ok("POST", "tenants", {"name": "Retained audit"})
    function_app.retain_development_history(SimpleNamespace())
    assert scalar("SELECT COUNT(*) FROM dbo.NwsRuns") == 0
    assert scalar("SELECT COUNT(*) FROM dbo.AuditEvents") == 1
