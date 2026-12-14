from datetime import UTC, datetime, timedelta
from unittest.mock import Mock

import pytest
from pydantic import ValidationError

from wavealert import service
from wavealert.auth import Actor
from wavealert.errors import ApiError

DEVICE = {"DeviceId": "unit", "TenantId": "tenant", "SiteId": "site", "Version": 4}
ACTOR = Actor("user", "object", "Operator")


def record(**changes):
    return {
        "Version": 2,
        "DeviceVersion": 4,
        "Color": "RED",
        "Reason": "Observed strong currents",
        "ExpiresAt": datetime.now(UTC).replace(tzinfo=None) + timedelta(hours=1),
        "OperatorName": "Test operator",
        **changes,
    }


def choice(**changes):
    return {
        "expectedVersion": 2,
        "expectedDeviceVersion": 4,
        "color": "RED",
        "reason": "Observed strong currents",
        "expiresAt": (datetime.now(UTC) + timedelta(hours=1)).isoformat(),
        **changes,
    }


def invoke(monkeypatch, records, method="GET", body=None, device=DEVICE):
    cursor = Mock()
    monkeypatch.setattr(service, "one", Mock(side_effect=records))
    result = service.warning_control(cursor, ACTOR, device, method, body or {})
    return result, cursor


@pytest.mark.parametrize(
    "stored,mode",
    [
        (None, "AUTOMATIC"),
        (record(Color=None), "AUTOMATIC"),
        (record(ExpiresAt=datetime(2000, 1, 1)), "EXPIRED"),
        (record(DeviceVersion=3), "ASSIGNMENT_CHANGED"),
        (record(), "OPERATOR"),
    ],
)
def test_read_controls_distinguishes_active_expired_and_moved_device(monkeypatch, stored, mode):
    value, cursor = invoke(monkeypatch, [stored])
    assert value["mode"] == mode
    assert (value["override"] is not None) == (mode == "OPERATOR")
    assert value["hardwareControlEnabled"] is False
    assert value["automaticColor"] is None
    assert value["deviceVersion"] == 4
    assert cursor.execute.call_count == 1


@pytest.mark.parametrize("existing", [None, record()])
def test_save_is_audited_and_never_sends_a_hardware_command(monkeypatch, existing):
    version = existing["Version"] if existing else 0
    value, cursor = invoke(
        monkeypatch,
        [existing, record(Version=version + 1)],
        "PUT",
        choice(expectedVersion=version),
    )
    assert value["version"] == version + 1
    statements = [call.args for call in cursor.execute.call_args_list]
    assert any("UPDATE dbo.DeviceWarningControl" in args[0] for args in statements) == bool(existing)
    audit = next(args for args in statements if "INSERT dbo.AuditEvents" in args[0])
    assert "SOFTWARE_OVERRIDE_SAVED" in audit
    assert '"hardwareCommandSent": false' in audit[-1]
    assert not any("UPDATE dbo.DeviceState" in args[0] for args in statements)


def test_end_override_clears_software_choice_and_audits(monkeypatch):
    value, cursor = invoke(
        monkeypatch,
        [record(), record(Version=3, Color=None)],
        "DELETE",
        {"expectedVersion": 2, "expectedDeviceVersion": 4},
    )
    assert value["mode"] == "AUTOMATIC" and value["override"] is None
    assert any("SOFTWARE_OVERRIDE_ENDED" in call.args for call in cursor.execute.call_args_list)


@pytest.mark.parametrize(
    "body,device,code",
    [
        (choice(expectedVersion=1), DEVICE, "VERSION_CONFLICT"),
        (choice(expectedDeviceVersion=3), DEVICE, "VERSION_CONFLICT"),
        (choice(), {**DEVICE, "SiteId": None}, "ASSIGNMENT_REQUIRED"),
        (choice(expiresAt="2000-01-01T00:00:00Z"), DEVICE, "INVALID_EXPIRY"),
        (choice(expiresAt="9999-12-31T23:59:59-12:00"), DEVICE, "INVALID_EXPIRY"),
    ],
)
def test_invalid_or_stale_saves_are_rejected(monkeypatch, body, device, code):
    with pytest.raises(ApiError) as caught:
        invoke(monkeypatch, [record()], "PUT", body, device)
    assert caught.value.code == code


@pytest.mark.parametrize(
    "changes",
    [
        {"color": "BLUE"},
        {"reason": "  "},
        {"reason": "x" * 501},
        {"expiresAt": "2027-01-01T00:00:00"},
        {"expiresAt": None},
        {"expectedVersion": -1},
        {"expectedDeviceVersion": 0},
        {"outputs": {"green": True}},
    ],
)
def test_override_payload_requires_valid_color_reason_timezone_and_versions(monkeypatch, changes):
    with pytest.raises(ValidationError):
        invoke(monkeypatch, [record()], "PUT", choice(**changes))


@pytest.mark.parametrize("stored", [None, record(Color=None), record(DeviceVersion=3)])
def test_cannot_cancel_another_assignment_or_nonexistent_override(monkeypatch, stored):
    with pytest.raises(ApiError) as caught:
        invoke(
            monkeypatch,
            [stored],
            "DELETE",
            {
                "expectedVersion": stored["Version"] if stored else 0,
                "expectedDeviceVersion": 4,
            },
        )
    assert caught.value.code == "NO_OVERRIDE"


def test_failed_read_after_write_is_not_reported_as_success(monkeypatch):
    with pytest.raises(RuntimeError, match="could not be read"):
        invoke(monkeypatch, [record(), None], "PUT", choice())


def test_control_lookup_locks_device_while_authorizing_current_scope(monkeypatch):
    cursor = Mock()
    monkeypatch.setattr(service, "one", lambda _: DEVICE)
    actor = Actor("user", "object", "Operator", (("tenant", "site"),))
    assert service.get_device(cursor, actor, "unit", lock=True) == DEVICE
    sql, *parameters = cursor.execute.call_args.args
    assert "WITH(UPDLOCK,HOLDLOCK)" in sql
    assert parameters == ["unit", "tenant", "site"]
