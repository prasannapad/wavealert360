import hashlib
from contextlib import contextmanager
from datetime import datetime
from unittest.mock import Mock
from uuid import uuid4

import pytest
from pydantic import ValidationError

from wavealert import service
from wavealert.errors import ApiError
from wavealert.models import CheckIn


@pytest.fixture
def payload():
    return {
        "bootId": str(uuid4()),
        "firmwareVersion": "bench-test",
        "reportedMode": "BENCH_TEST",
        "appliedVersion": 0,
        "outputs": {"red": True, "yellow": False, "green": False},
    }


@pytest.fixture
def device_database(monkeypatch):
    secret = "s" * 64
    cursor = Mock()
    cursor.fetchone.return_value = (
        hashlib.sha256(secret.encode()).hexdigest(),
        str(uuid4()),
        "WA360-000001",
        None,
        7,
    )

    @contextmanager
    def transaction():
        yield cursor

    monkeypatch.setattr(service, "transaction", transaction)
    return cursor, f"{uuid4()}.{secret}"


def test_check_in_remains_commissioning_even_when_device_reports_on(device_database, payload):
    cursor, credential = device_database
    result = service.device_check_in("Bearer " + credential, payload)
    assert result["desiredState"]["mode"] == "COMMISSIONING"
    assert result["desiredState"]["outputs"] == {"red": False, "yellow": False, "green": False}
    assert result["desiredState"]["warning"] is None
    assert result["desiredState"]["version"] == 7
    assert datetime.fromisoformat(result["desiredState"]["validUntil"]) > datetime.fromisoformat(
        result["serverTime"]
    )
    assert cursor.execute.call_count == 2


def test_wrong_credential_never_updates_state(device_database, payload):
    cursor, credential = device_database
    with pytest.raises(ApiError) as caught:
        service.device_check_in("Bearer " + credential[:-1] + "x", payload)
    assert caught.value.status == 401
    assert cursor.execute.call_count == 1


def test_revoked_credential_rejected(device_database, payload):
    cursor, credential = device_database
    cursor.fetchone.return_value = None
    with pytest.raises(ApiError):
        service.device_check_in("Bearer " + credential, payload)
    assert cursor.execute.call_count == 1


def test_device_cannot_claim_site(payload):
    payload["siteId"] = str(uuid4())
    with pytest.raises(ValidationError):
        CheckIn.model_validate(payload)


def test_device_outputs_require_actual_booleans(payload):
    payload["outputs"]["green"] = "false"
    with pytest.raises(ValidationError):
        CheckIn.model_validate(payload)


@pytest.mark.parametrize(
    "authorization",
    ["", "Basic ignored", "Bearer missing-separator", "Bearer x.short", "Bearer not-a-uuid." + "s" * 64],
)
def test_malformed_device_credentials_are_rejected_before_database(authorization, payload):
    with pytest.raises(ApiError) as caught:
        service.device_check_in(authorization, payload)
    assert caught.value.status == 401
