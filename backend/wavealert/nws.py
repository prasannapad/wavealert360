import json
import logging
import os
from datetime import UTC, datetime
from uuid import uuid4

import pyodbc
import requests
from azure.storage.blob import BlobServiceClient, ContentSettings

from wavealert.db import credential, rows, transaction

logger = logging.getLogger(__name__)
MAX_RESPONSE_BYTES = 2_000_000


def parse_alerts(document: dict) -> list[dict]:
    if (
        not isinstance(document, dict)
        or document.get("type") != "FeatureCollection"
        or not isinstance(document.get("features"), list)
    ):
        raise ValueError("NWS response is not a FeatureCollection.")
    alerts = []
    for feature in document["features"]:
        if not isinstance(feature, dict):
            raise ValueError("NWS feature is not an object.")
        properties = feature.get("properties")
        if not isinstance(properties, dict) or not properties.get("event"):
            raise ValueError("NWS alert properties are missing.")
        for field in ("sent", "expires"):
            value = properties.get(field)
            if not isinstance(value, str):
                raise ValueError(f"NWS {field} timestamp is missing.")
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
            if parsed.tzinfo is None:
                raise ValueError(f"NWS {field} timestamp lacks an offset.")
        alerts.append(
            {
                key: properties.get(key)
                for key in (
                    "id",
                    "event",
                    "headline",
                    "severity",
                    "certainty",
                    "urgency",
                    "sent",
                    "effective",
                    "onset",
                    "expires",
                    "ends",
                    "status",
                    "messageType",
                    "instruction",
                )
            }
        )
    return alerts


def scheduled_jobs() -> list[str]:
    scheduled = datetime.now(UTC).replace(second=0, microsecond=0).isoformat()
    with transaction() as cursor:
        cursor.execute("SELECT SiteId FROM dbo.Sites")
        return [json.dumps({"siteId": str(row["SiteId"]), "scheduledAt": scheduled}) for row in rows(cursor)]


def process_site(site_id: str, scheduled_at: datetime):
    run_id = str(uuid4())
    scheduled_at = scheduled_at.astimezone(UTC).replace(tzinfo=None)
    with transaction() as cursor:
        cursor.execute("SELECT Latitude,Longitude FROM dbo.Sites WHERE SiteId=?", site_id)
        site = cursor.fetchone()
        if site is None:
            raise ValueError("NWS job references a missing site.")
        try:
            cursor.execute(
                "INSERT dbo.NwsRuns(RunId,SiteId,ScheduledAt,Status) VALUES(?,?,?,'PROCESSING')",
                run_id,
                site_id,
                scheduled_at,
            )
        except pyodbc.IntegrityError as error:
            if "2627" not in str(error) and "2601" not in str(error):
                raise
            logger.info("Skipping duplicate NWS job for site %s", site_id)
            return
    try:
        with requests.get(
            "https://api.weather.gov/alerts/active",
            params={"point": f"{site[0]},{site[1]}"},
            headers={"User-Agent": os.environ["NWS_USER_AGENT"], "Accept": "application/geo+json"},
            timeout=(5, 20),
            stream=True,
        ) as response:
            response.raise_for_status()
            content = bytearray()
            for chunk in response.iter_content(16384):
                content.extend(chunk)
                if len(content) > MAX_RESPONSE_BYTES:
                    raise ValueError("NWS response exceeds the configured size limit.")
        document = json.loads(content)
        alerts = parse_alerts(document)
        blob_name = f"nws/{site_id}/{scheduled_at:%Y/%m/%d}/{run_id}.json"
        with BlobServiceClient(os.environ["BLOB_ACCOUNT_URL"], credential=credential) as blob:
            blob.get_blob_client("evidence", blob_name).upload_blob(
                bytes(content),
                overwrite=False,
                content_settings=ContentSettings(content_type="application/geo+json"),
            )
    except (requests.RequestException, ValueError) as error:
        logger.warning("NWS retrieval failed for site %s: %s", site_id, type(error).__name__)
        record_failure(run_id, site_id, scheduled_at, type(error).__name__)
        return
    except Exception:
        logger.exception("NWS evidence persistence failed for site %s", site_id)
        record_failure(run_id, site_id, scheduled_at, "EVIDENCE_STORAGE_FAILURE")
        raise
    with transaction() as cursor:
        cursor.execute(
            """UPDATE dbo.NwsRuns SET Status='OK',CompletedAt=SYSUTCDATETIME(),EvidenceBlob=? WHERE RunId=?""",
            blob_name,
            run_id,
        )
        cursor.execute(
            """UPDATE dbo.SiteState SET SourceStatus='OK',LastAttemptAt=SYSUTCDATETIME(),
               LastSuccessAt=SYSUTCDATETIME(),ScheduledAt=?,AlertsJson=?,EvidenceBlob=?,ErrorCode=NULL
               WHERE SiteId=? AND (ScheduledAt IS NULL OR ScheduledAt<=?)""",
            scheduled_at,
            json.dumps(alerts),
            blob_name,
            site_id,
            scheduled_at,
        )
    logger.info(
        "NWS observation saved for site %s; %d alerts; live decisions disabled.", site_id, len(alerts)
    )


def record_failure(run_id, site_id, scheduled_at, code):
    with transaction() as cursor:
        cursor.execute(
            "UPDATE dbo.NwsRuns SET Status='ERROR',ErrorCode=?,CompletedAt=SYSUTCDATETIME() WHERE RunId=?",
            code,
            run_id,
        )
        cursor.execute(
            """UPDATE dbo.SiteState SET SourceStatus='ERROR',LastAttemptAt=SYSUTCDATETIME(),
               ScheduledAt=?,ErrorCode=? WHERE SiteId=? AND (ScheduledAt IS NULL OR ScheduledAt<=?)""",
            scheduled_at,
            code,
            site_id,
            scheduled_at,
        )
