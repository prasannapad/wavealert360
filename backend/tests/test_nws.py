import json
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from unittest.mock import Mock
from uuid import uuid4

import pyodbc
import pytest
import requests

from wavealert import nws


@pytest.fixture
def worker(monkeypatch):
    cursor = Mock()
    cursor.fetchone.return_value = (37.4, -122.4)

    @contextmanager
    def transaction():
        yield cursor

    monkeypatch.setattr(nws, "transaction", transaction)
    monkeypatch.setenv("NWS_USER_AGENT", "WaveAlert360-Test (https://example.test)")
    monkeypatch.setenv("BLOB_ACCOUNT_URL", "https://storage.example.test")
    response = Mock()
    response.iter_content.return_value = [b'{"type":"FeatureCollection","features":[]}']
    response.__enter__ = Mock(return_value=response)
    response.__exit__ = Mock(return_value=False)
    get = Mock(return_value=response)
    monkeypatch.setattr(nws.requests, "get", get)
    blob = Mock()
    blob.__enter__ = Mock(return_value=blob)
    blob.__exit__ = Mock(return_value=False)
    monkeypatch.setattr(nws, "BlobServiceClient", Mock(return_value=blob))
    return cursor, response, get, blob


def test_valid_alerts_preserve_observations_without_warning_decisions():
    properties = {
        "event": "High Surf Warning",
        "sent": "2026-01-01T00:00:00Z",
        "expires": "2026-01-01T02:00:00+01:00",
        "instruction": "Keep away from the surf.",
    }
    alerts = nws.parse_alerts({"type": "FeatureCollection", "features": [{"properties": properties}]})
    assert alerts[0]["event"] == properties["event"]
    assert alerts[0]["instruction"] == properties["instruction"]
    assert "decision" not in alerts[0] and "outputs" not in alerts[0]
    for invalid in [{"sent": None}, {"expires": 42}, {"expires": "not-a-date"}]:
        with pytest.raises(ValueError):
            nws.parse_alerts(
                {"type": "FeatureCollection", "features": [{"properties": {**properties, **invalid}}]}
            )


def test_scheduling_rounds_utc_and_serializes_all_site_ids(worker, monkeypatch):
    cursor, *_ = worker
    identities = [uuid4(), uuid4()]
    monkeypatch.setattr(nws, "rows", lambda _: [{"SiteId": value} for value in identities])
    jobs = [json.loads(value) for value in nws.scheduled_jobs()]
    assert [job["siteId"] for job in jobs] == [str(value) for value in identities]
    assert all(datetime.fromisoformat(job["scheduledAt"]).second == 0 for job in jobs)
    assert all(datetime.fromisoformat(job["scheduledAt"]).utcoffset() == timedelta(0) for job in jobs)
    cursor.execute.assert_called_with("SELECT SiteId FROM dbo.Sites")


def test_worker_persists_raw_evidence_before_marking_source_current(worker):
    cursor, response, get, blob = worker
    identity = str(uuid4())
    scheduled = datetime(2026, 1, 1, tzinfo=UTC)
    nws.process_site(identity, scheduled)
    assert get.call_args.args == ("https://api.weather.gov/alerts/active",)
    assert get.call_args.kwargs["params"] == {"point": "37.4,-122.4"}
    assert get.call_args.kwargs["timeout"] == (5, 20)
    response.raise_for_status.assert_called_once()
    args = blob.get_blob_client.call_args.args
    assert args[0] == "evidence" and args[1].startswith(f"nws/{identity}/2026/01/01/")
    upload = blob.get_blob_client.return_value.upload_blob.call_args
    assert json.loads(upload.args[0])["features"] == []
    assert upload.kwargs["overwrite"] is False
    sql = cursor.execute.call_args.args[0]
    assert "SourceStatus='OK'" in sql and "ScheduledAt<=?" in sql
    assert "WarningDecision" not in sql


def test_missing_sites_and_duplicate_schedules_do_not_fetch(worker):
    cursor, _, get, _ = worker
    cursor.fetchone.return_value = None
    with pytest.raises(ValueError, match="missing site"):
        nws.process_site(str(uuid4()), datetime.now(UTC))
    get.assert_not_called()
    cursor.fetchone.return_value = (0, 0)
    for code in ["2627", "2601", "other"]:

        def execute(sql, *args, code=code):
            if "INSERT dbo.NwsRuns" in sql:
                raise pyodbc.IntegrityError(code)

        cursor.execute.side_effect = execute
        if code == "other":
            with pytest.raises(pyodbc.IntegrityError):
                nws.process_site(str(uuid4()), datetime.now(UTC))
        else:
            nws.process_site(str(uuid4()), datetime.now(UTC))
    get.assert_not_called()


@pytest.mark.parametrize("failure", ["network", "http", "oversize", "json", "shape"])
def test_retrieval_failures_preserve_last_success_and_never_clear_beach(worker, failure):
    cursor, response, get, blob = worker
    if failure == "network":
        get.side_effect = requests.ConnectionError("network unavailable")
    elif failure == "http":
        response.raise_for_status.side_effect = requests.HTTPError("503")
    elif failure == "oversize":
        response.iter_content.return_value = [b"x" * (nws.MAX_RESPONSE_BYTES + 1)]
    elif failure == "json":
        response.iter_content.return_value = [b"not-json"]
    else:
        response.iter_content.return_value = [b"{}"]
    nws.process_site(str(uuid4()), datetime.now(UTC))
    blob.get_blob_client.assert_not_called()
    sql = cursor.execute.call_args.args[0]
    assert "SourceStatus='ERROR'" in sql and "ScheduledAt<=?" in sql
    assert "LastSuccessAt=" not in sql and "WarningDecision" not in sql


def test_evidence_errors_are_recorded_and_propagated_for_queue_retry(worker):
    cursor, _, _, blob = worker
    blob.get_blob_client.return_value.upload_blob.side_effect = RuntimeError("storage unavailable")
    with pytest.raises(RuntimeError, match="storage unavailable"):
        nws.process_site(str(uuid4()), datetime.now(UTC))
    assert cursor.execute.call_args.args[2] == "EVIDENCE_STORAGE_FAILURE"
