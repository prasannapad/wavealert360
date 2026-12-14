import json
import logging
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from unittest.mock import Mock
from uuid import uuid4

import azure.functions as func
import pyodbc
import pytest

import function_app
from wavealert.auth import Actor
from wavealert.models import TenantCreate


def request(method="GET", path="me", body=None, raw=None):
    return func.HttpRequest(
        method,
        "https://test/api/v1/" + path,
        headers={"Authorization": "Bearer fixture"},
        route_params={"path": path},
        params={"limit": "3"},
        body=raw if raw is not None else json.dumps(body or {}).encode(),
    )


def test_serialization_and_headers():
    identifier = uuid4()
    naive = datetime(2026, 1, 1)
    aware = datetime(2026, 1, 1, tzinfo=UTC) + timedelta(hours=2)
    response = function_app.respond({"id": identifier, "naive": naive, "aware": aware}, 201)
    result = json.loads(response.get_body())
    assert result == {
        "id": str(identifier),
        "naive": naive.replace(tzinfo=UTC).isoformat(),
        "aware": aware.isoformat(),
    }
    assert response.status_code == 201 and response.headers["Cache-Control"] == "no-store"
    assert response.headers["X-Content-Type-Options"] == "nosniff"
    with pytest.raises(TypeError):
        function_app.serialize(object())


@pytest.mark.parametrize("body", [b"invalid", b"[]", b"null", b'"text"'])
def test_non_object_and_malformed_json_rejected(body):
    with pytest.raises(Exception) as caught:
        function_app.request_body(request("POST", raw=body))
    assert caught.value.code == "INVALID_JSON"


def test_payload_size_boundary():
    assert function_app.request_body(request("POST", raw=b"{}" + b" " * 32766)) == {}
    with pytest.raises(Exception) as caught:
        function_app.request_body(request("POST", raw=b"{}" + b" " * 32767))
    assert caught.value.status == 413


def test_validation_conflicts_and_non_finite_json_are_explicit(caplog):
    def invalid():
        return TenantCreate(name=""), 200

    response = function_app.boundary(invalid)
    assert response.status_code == 422 and json.loads(response.get_body())["error"]["fields"] == [["name"]]
    response = function_app.boundary(Mock(side_effect=pyodbc.IntegrityError("duplicate")))
    assert response.status_code == 409
    assert "Database rejected" in caplog.text
    assert function_app.boundary(lambda: ({"invalid": float("nan")}, 200)).status_code == 500


def test_http_entrypoints_dispatch_authorized_requests_and_invites(monkeypatch):
    actor = Actor(str(uuid4()), str(uuid4()), "PlatformAdmin")
    authenticate = Mock(return_value=actor)
    monkeypatch.setattr(function_app, "authenticate", authenticate)
    handle = Mock(return_value=({"ok": True}, 200))
    monkeypatch.setattr(function_app.service, "handle", handle)
    assert function_app.portal_api(request()).status_code == 200
    assert handle.call_args.args[0:4] == ("GET", "me", {}, actor)
    assert authenticate.call_args.args == ("Bearer fixture",)
    assert function_app.portal_api(request("PUT", "sites/test/policy", {"document": {}})).status_code == 200
    invite = Mock(return_value={"invited": True})
    monkeypatch.setattr(function_app.service, "invite_user", invite)
    assert (
        function_app.portal_api(
            request("POST", "/access/invite/", {"email": "operator@example.test"})
        ).status_code
        == 201
    )
    invite.assert_called_once_with(actor, {"email": "operator@example.test"})
    check_in = Mock(return_value={"desiredState": {"mode": "COMMISSIONING"}})
    monkeypatch.setattr(function_app.service, "device_check_in", check_in)
    assert function_app.device_api(request("POST", body={"reportedMode": "FAULT"})).status_code == 200
    assert check_in.call_args.args == ("Bearer fixture", {"reportedMode": "FAULT"})
    assert json.loads(function_app.health(request()).get_body())["liveControl"] is False


def test_scheduling_is_opt_in(monkeypatch):
    jobs = Mock()
    scheduled = Mock(return_value=["job"])
    monkeypatch.setattr(function_app.nws, "scheduled_jobs", scheduled)
    monkeypatch.delenv("NWS_ENABLED", raising=False)
    function_app.schedule_nws(Mock(), jobs)
    jobs.set.assert_not_called()
    monkeypatch.setenv("NWS_ENABLED", "TRUE")
    function_app.schedule_nws(Mock(), jobs)
    jobs.set.assert_called_once_with(["job"])


@pytest.mark.parametrize(
    "path,expected",
    [
        ("devices/unit/warning-control", {"expectedVersion": 2, "expectedDeviceVersion": 3}),
        ("devices/unit/credentials", {}),
        ("access/scope", {}),
    ],
)
def test_delete_preserves_warning_control_versions_without_changing_legacy_routes(
    monkeypatch, path, expected
):
    actor = Actor(str(uuid4()), str(uuid4()), "Operator")
    monkeypatch.setattr(function_app, "authenticate", lambda _: actor)
    handle = Mock(return_value=({"ok": True}, 200))
    monkeypatch.setattr(function_app.service, "handle", handle)
    payload = {"expectedVersion": 2, "expectedDeviceVersion": 3}
    assert function_app.portal_api(request("DELETE", path, payload)).status_code == 200
    assert handle.call_args.args[2] == expected


def test_queue_validates_identifiers_json_and_timezone(monkeypatch):
    process = Mock()
    monkeypatch.setattr(function_app.nws, "process_site", process)
    identity = str(uuid4())
    message = Mock()
    message.get_body.return_value = json.dumps(
        {"siteId": identity, "scheduledAt": "2026-01-01T00:00:00+00:00"}
    ).encode()
    function_app.fetch_nws(message)
    process.assert_called_once_with(identity, datetime(2026, 1, 1, tzinfo=UTC))
    for data in [
        b"invalid",
        b"{}",
        json.dumps({"siteId": "invalid", "scheduledAt": "x"}).encode(),
        json.dumps({"siteId": identity, "scheduledAt": "2026-01-01T00:00:00"}).encode(),
    ]:
        message.get_body.return_value = data
        with pytest.raises((ValueError, KeyError)):
            function_app.fetch_nws(message)


@pytest.mark.parametrize("counts,expected", [([0], 0), ([5000, 3], 5003), ([5000] * 20, 100000)])
def test_retention_is_bounded_and_only_deletes_nws_runs(monkeypatch, caplog, counts, expected):
    caplog.set_level(logging.INFO)
    calls = []

    @contextmanager
    def transaction():
        cursor = Mock(rowcount=counts[len(calls)])
        calls.append(cursor)
        yield cursor

    monkeypatch.setattr(function_app, "transaction", transaction)
    function_app.retain_development_history(Mock())
    assert len(calls) == len(counts)
    for cursor in calls:
        sql = cursor.execute.call_args.args[0]
        assert "DELETE TOP(5000) FROM dbo.NwsRuns" in sql and "-30" in sql
        assert "AuditEvents" not in sql
    assert str(expected) in caplog.text
