import hashlib
import json
from contextlib import contextmanager
from unittest.mock import Mock
from uuid import uuid4

import pytest

from wavealert import service
from wavealert.auth import Actor
from wavealert.errors import ApiError
from wavealert.models import AccessGrant


@pytest.fixture
def database(monkeypatch):
    cursor = Mock()
    cursor.rowcount = 1
    cursor.fetchone.return_value = None

    @contextmanager
    def transaction():
        yield cursor

    monkeypatch.setattr(service, "transaction", transaction)
    monkeypatch.setattr(service, "rows", lambda _: [{"record": "visible"}])
    return cursor


@pytest.fixture
def admin():
    return Actor(str(uuid4()), str(uuid4()), "PlatformAdmin")


@pytest.fixture
def site(monkeypatch):
    value = {"SiteId": str(uuid4()), "TenantId": str(uuid4()), "Name": "Test beach"}
    monkeypatch.setattr(service, "get_site", Mock(return_value=value))
    return value


@pytest.fixture
def device(monkeypatch):
    value = {"DeviceId": str(uuid4()), "TenantId": str(uuid4()), "SiteId": str(uuid4())}
    monkeypatch.setattr(service, "get_device", Mock(return_value=value))
    return value


def expect_error(code, callback):
    with pytest.raises(ApiError) as caught:
        callback()
    assert caught.value.code == code
    return caught.value


@pytest.mark.parametrize(
    "params",
    [{"limit": "x"}, {"offset": None}, {"limit": 0}, {"limit": 201}, {"offset": -1}, {"offset": 1000001}],
)
def test_invalid_pagination_is_explicit(params):
    expect_error("INVALID_PAGE", lambda: service.pagination(params))


def test_pagination_boundaries_and_identifier():
    assert service.pagination({}) == (100, 0)
    assert service.pagination({"limit": "200", "offset": "1000000"}) == (200, 1000000)
    identity = str(uuid4())
    assert service.identifier(identity.upper()) == identity
    expect_error("INVALID_ID", lambda: service.identifier("not-an-id"))


@pytest.mark.parametrize("kind", ["site", "device"])
def test_lookup_requires_matching_scope_and_returns_not_found(database, monkeypatch, kind):
    actor = Actor(str(uuid4()), str(uuid4()), "Operator", ((str(uuid4()), str(uuid4())),))
    lookup = service.get_site if kind == "site" else service.get_device
    monkeypatch.setattr(service, "one", lambda _: None)
    expect_error("NOT_FOUND", lambda: lookup(database, actor, str(uuid4())))
    query, *parameters = database.execute.call_args.args
    assert "TenantId=?" in query and "SiteId=?" in query
    assert parameters[1:] == list(actor.memberships[0])
    monkeypatch.setattr(service, "one", lambda _: {"name": "authorized"})
    assert lookup(database, actor, str(uuid4())) == {"name": "authorized"}


def test_me_exposes_scopes_and_disabled_capabilities_without_opening_database(admin):
    value, status = service.handle("GET", "me", {}, admin, {})
    assert status == 200 and value["role"] == "PlatformAdmin"
    assert value["capabilities"] == {
        "liveControl": False,
        "policyActivation": False,
        "commissioningOnly": True,
    }


@pytest.mark.parametrize("role,assigned", [("PlatformAdmin", False), ("Operator", False), ("Operator", True)])
@pytest.mark.parametrize("path", ["tenants", "sites", "devices"])
def test_list_routes_scope_queries_and_pagination(database, role, assigned, path):
    actor = Actor(str(uuid4()), str(uuid4()), role, ((str(uuid4()), None),) if assigned else ())
    query = {"limit": "7", "offset": "2"}
    if path == "sites":
        query["tenantId"] = str(uuid4())
    if path == "devices":
        query["siteId"] = str(uuid4())
    value, status = service.handle("GET", path, {}, actor, query)
    assert (value, status) == ([{"record": "visible"}], 200)
    sql, *arguments = database.execute.call_args.args
    assert arguments[-2:] == [2, 7]
    if role == "Operator":
        assert ("TenantId" in sql) if assigned else ("1=0" in sql)


def test_create_tenant_site_and_device_audits_without_hardware(database, admin):
    tenant, status = service.handle("POST", "tenants", {"name": "Test tenant"}, admin, {})
    assert status == 201 and tenant["name"] == "Test tenant"
    value, status = service.handle(
        "POST",
        "sites",
        {"tenantId": tenant["tenantId"], "name": "North", "latitude": 37.4, "longitude": -122.4},
        admin,
        {},
    )
    assert status == 201 and value["siteId"]
    database.fetchone.return_value = (1000001,)
    value, status = service.handle("POST", "devices", {"factoryMac": "02:AA:BB:CC:DD:EE"}, admin, {})
    assert status == 201 and value["unitId"] == "WA360-1000001"
    assert value["mode"] == "COMMISSIONING"
    statements = [call.args[0] for call in database.execute.call_args_list]
    assert sum("INSERT dbo.AuditEvents" in sql for sql in statements) == 3
    assert any("INSERT dbo.SiteState" in sql for sql in statements)
    assert any("INSERT dbo.DeviceState" in sql for sql in statements)


@pytest.mark.parametrize(
    "path,method",
    [
        ("tenants", "POST"),
        ("sites", "POST"),
        ("devices", "POST"),
        ("access", "GET"),
        ("access", "POST"),
        ("audit", "GET"),
        ("admin/health", "GET"),
        ("access/" + str(uuid4()), "DELETE"),
        ("users/" + str(uuid4()) + "/disable", "POST"),
    ],
)
def test_operator_cannot_use_administrative_routes(database, path, method):
    expect_error("FORBIDDEN", lambda: service.handle(method, path, {}, Actor("u", "o", "Operator"), {}))
    database.execute.assert_not_called()


@pytest.mark.parametrize("path", ["history", "policy"])
def test_site_read_routes(database, admin, site, monkeypatch, path):
    monkeypatch.setattr(service, "one", lambda _: None)
    value, status = service.handle("GET", f"sites/{site['SiteId']}/{path}", {}, admin, {})
    assert status == 200
    if path == "policy":
        assert value == {"version": 0, "status": "NOT_CONFIGURED", "documentJson": "{}"}
        monkeypatch.setattr(service, "one", lambda _: {"version": 2})
        assert service.handle("GET", f"sites/{site['SiteId']}/policy", {}, admin, {})[0]["version"] == 2
    else:
        assert value == [{"record": "visible"}]


@pytest.mark.parametrize("current", [None, (2,)])
def test_policy_create_update_remain_drafts(database, admin, site, current):
    database.fetchone.return_value = current
    version = current[0] if current else 0
    result, status = service.handle(
        "PUT",
        f"sites/{site['SiteId']}/policy",
        {"expectedVersion": version, "document": {"criteria": []}},
        admin,
        {},
    )
    assert (result, status) == ({"version": version + 1, "status": "DRAFT", "active": False}, 200)


def test_policy_conflicts_size_and_operator_restrictions(database, admin, site):
    path = f"sites/{site['SiteId']}/policy"
    database.fetchone.return_value = (2,)
    expect_error(
        "VERSION_CONFLICT",
        lambda: service.handle("PUT", path, {"expectedVersion": 0, "document": {}}, admin, {}),
    )
    expect_error(
        "POLICY_TOO_LARGE",
        lambda: service.handle(
            "PUT", path, {"expectedVersion": 2, "document": {"text": "x" * 16001}}, admin, {}
        ),
    )
    expect_error("FORBIDDEN", lambda: service.handle("PUT", path, {}, Actor("u", "o", "Operator"), {}))


def test_device_assignment_relocation_and_unassignment(database, admin, device, site):
    path = f"devices/{device['DeviceId']}/assignment"
    for selected in [site["SiteId"], None]:
        value, status = service.handle(
            "PUT", path, {"siteId": selected, "position": "North stairs", "expectedVersion": 1}, admin, {}
        )
        assert (value, status) == ({"version": 2, "mode": "COMMISSIONING"}, 200)
    database.rowcount = 0
    expect_error(
        "VERSION_CONFLICT",
        lambda: service.handle("PUT", path, {"siteId": None, "expectedVersion": 1}, admin, {}),
    )


def test_device_credentials_history_acknowledgement_and_control_lock(database, admin, device):
    root = f"devices/{device['DeviceId']}"
    value, status = service.handle("POST", root + "/credentials", {}, admin, {})
    credential_id, secret = value["credential"].split(".")
    assert status == 201 and value["showOnce"] is True and credential_id and len(secret) >= 32
    insert = next(c for c in database.execute.call_args_list if "INSERT dbo.DeviceCredentials" in c.args[0])
    assert insert.args[-1] == hashlib.sha256(secret.encode()).hexdigest()
    assert secret not in repr(database.execute.call_args_list)
    assert service.handle("DELETE", root + "/credentials", {}, admin, {}) == ({"revoked": True}, 200)
    assert service.handle("GET", root + "/history", {}, admin, {})[1] == 200
    operator = Actor(str(uuid4()), str(uuid4()), "Operator")
    result, status = service.handle(
        "POST", root + "/acknowledgements", {"reason": "Checked report"}, operator, {}
    )
    assert status == 201 and result == {"acknowledged": True, "hardwareFaultCleared": False}
    for route in ["tests", "overrides"]:
        expect_error(
            "LIVE_CONTROL_DISABLED",
            lambda route=route: service.handle("POST", root + "/" + route, {}, admin, {}),
        )
    for route, method in [
        ("history", "GET"),
        ("assignment", "PUT"),
        ("credentials", "POST"),
        ("credentials", "DELETE"),
    ]:
        expect_error(
            "FORBIDDEN",
            lambda method=method, route=route: service.handle(method, root + "/" + route, {}, operator, {}),
        )


def test_warning_control_route_reads_software_state_under_device_lock(database, admin, device, monkeypatch):
    device["Version"] = 1
    monkeypatch.setattr(service, "one", lambda _: None)
    state, status = service.handle("GET", f"devices/{device['DeviceId']}/warning-control", {}, admin, {})
    assert status == 200 and state["mode"] == "AUTOMATIC"
    assert state["hardwareControlEnabled"] is False


def test_access_listing_revoke_disable_health_and_unknown_routes(database, admin, site, device):
    assert service.handle("GET", "access", {}, admin, {})[1] == 200
    assert service.handle("GET", "audit", {}, admin, {})[1] == 200
    database.fetchone.return_value = (admin.user_id,)
    assert service.handle("DELETE", f"access/{uuid4()}", {}, admin, {}) == ({"revoked": True}, 200)
    database.fetchone.return_value = None
    expect_error("NOT_FOUND", lambda: service.handle("DELETE", f"access/{uuid4()}", {}, admin, {}))
    expect_error(
        "SELF_DISABLE", lambda: service.handle("POST", f"users/{admin.user_id}/disable", {}, admin, {})
    )
    assert service.handle("POST", f"users/{uuid4()}/disable", {}, admin, {}) == ({"disabled": True}, 200)
    database.rowcount = 0
    expect_error("NOT_FOUND", lambda: service.handle("POST", f"users/{uuid4()}/disable", {}, admin, {}))
    database.fetchone.return_value = (None,)
    assert service.handle("GET", "admin/health", {}, admin, {})[0]["liveControl"] is False
    for method, path in [
        ("GET", "unknown"),
        ("PUT", "tenants"),
        ("GET", "sites/a/other"),
        ("GET", f"devices/{uuid4()}/other"),
        ("POST", f"sites/{uuid4()}/history"),
        ("DELETE", f"sites/{uuid4()}/policy"),
    ]:
        expect_error(
            "NOT_FOUND", lambda method=method, path=path: service.handle(method, path, {}, admin, {})
        )


@pytest.mark.parametrize(
    "existing", [None, ("existing-user", "Operator"), ("existing-user", "PlatformAdmin")]
)
@pytest.mark.parametrize("role", ["Operator", "PlatformAdmin"])
@pytest.mark.parametrize("assigned_site", [False, True])
def test_grant_creates_or_updates_roles_and_scope_idempotently(
    database, admin, site, existing, role, assigned_site
):
    data = AccessGrant(
        objectId=uuid4(),
        displayName="Test user",
        role=role,
        tenantId=site["TenantId"] if role == "Operator" else None,
        siteId=site["SiteId"] if role == "Operator" and assigned_site else None,
    )
    database.fetchone.side_effect = (
        [(site["TenantId"],), existing, None] if role == "Operator" else [existing]
    )
    result = service.grant_access(database, admin, data)
    assert result["role"] == role and result["userId"]
    if role == "Operator":
        database.fetchone.side_effect = [
            (site["TenantId"],),
            (result["userId"], role),
            ("existing-assignment",),
        ]
        assert service.handle("POST", "access", data.model_dump(mode="json"), admin, {})[1] == 201


def test_grant_rejects_inconsistent_scopes_and_self_demotion(database, admin, site):
    base = {"objectId": str(uuid4()), "displayName": "User", "role": "Operator"}
    expect_error("TENANT_REQUIRED", lambda: service.grant_access(database, admin, AccessGrant(**base)))
    database.fetchone.return_value = None
    expect_error(
        "NOT_FOUND",
        lambda: service.grant_access(database, admin, AccessGrant(**base, tenantId=site["TenantId"])),
    )
    database.fetchone.return_value = ("exists",)
    expect_error(
        "INVALID_SCOPE",
        lambda: service.grant_access(
            database, admin, AccessGrant(**base, tenantId=uuid4(), siteId=site["SiteId"])
        ),
    )
    for scope in [{"tenantId": uuid4()}, {"siteId": uuid4()}]:
        expect_error(
            "INVALID_SCOPE",
            lambda scope=scope: service.grant_access(
                database,
                admin,
                AccessGrant(objectId=uuid4(), displayName="User", role="PlatformAdmin", **scope),
            ),
        )
    expect_error(
        "SELF_DEMOTION",
        lambda: service.grant_access(
            database, admin, AccessGrant(**{**base, "objectId": admin.object_id}, tenantId=site["TenantId"])
        ),
    )


@pytest.mark.parametrize(
    "email", [None, 42, "", "missing-at", "two@@example.test", "with space@example.test", "x" * 255]
)
def test_invitation_rejects_invalid_email_before_external_call(database, admin, email, monkeypatch):
    post = Mock()
    monkeypatch.setattr(service.requests, "post", post)
    expect_error("INVALID_EMAIL", lambda: service.invite_user(admin, {"email": email}))
    post.assert_not_called()


def test_invitation_validates_scope_and_handles_graph_results(database, admin, site, monkeypatch):
    payload = {
        "email": "operator@example.test",
        "displayName": "Test operator",
        "role": "Operator",
        "tenantId": site["TenantId"],
        "siteId": site["SiteId"],
    }
    monkeypatch.setenv("PORTAL_URL", "https://portal.example.test")
    monkeypatch.setattr(service.credential, "get_token", Mock(return_value=Mock(token="test-token")))
    response = Mock(status_code=201)
    invited_id = str(uuid4())
    response.json.return_value = {"invitedUser": {"id": invited_id}, "status": "PendingAcceptance"}
    post = Mock(return_value=response)
    monkeypatch.setattr(service.requests, "post", post)
    database.fetchone.side_effect = [("tenant",), ("tenant",), None, None]
    value = service.invite_user(admin, payload)
    assert value["role"] == "Operator" and value["invitationStatus"] == "PendingAcceptance"
    assert post.call_args.kwargs["json"]["inviteRedirectUrl"] == "https://portal.example.test"
    assert post.call_args.kwargs["json"]["sendInvitationMessage"] is True
    assert json.dumps(post.call_args.kwargs["json"]).find(invited_id) == -1
    database.fetchone.side_effect = None
    database.fetchone.return_value = ("tenant",)
    response.status_code = 403
    expect_error("INVITATION_FAILED", lambda: service.invite_user(admin, payload))
    database.fetchone.return_value = None
    expect_error("NOT_FOUND", lambda: service.invite_user(admin, payload))
    database.fetchone.return_value = ("tenant",)
    expect_error("INVALID_SCOPE", lambda: service.invite_user(admin, {**payload, "tenantId": str(uuid4())}))
    for override in [{"role": "PlatformAdmin"}, {"tenantId": None}]:
        expect_error(
            "INVALID_SCOPE", lambda override=override: service.invite_user(admin, {**payload, **override})
        )
    no_site = {**payload, "siteId": None}
    response.status_code = 201
    database.fetchone.side_effect = [("tenant",), ("tenant",), None, None]
    assert service.invite_user(admin, no_site)["userId"]


@pytest.mark.parametrize("path", ["sites", "devices"])
def test_unfiltered_lists_and_unsupported_methods(database, admin, path):
    assert service.handle("GET", path, {}, admin, {})[1] == 200
    expect_error("NOT_FOUND", lambda: service.handle("DELETE", path, {}, admin, {}))
    expect_error("NOT_FOUND", lambda: service.handle("DELETE", "access", {}, admin, {}))
