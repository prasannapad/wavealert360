import json
import logging
import os
import typing
from datetime import UTC, datetime
from uuid import UUID

import azure.functions as func
import pyodbc
from pydantic import ValidationError

from wavealert import nws, service
from wavealert.auth import authenticate
from wavealert.db import transaction
from wavealert.errors import ApiError

app = func.FunctionApp(http_auth_level=func.AuthLevel.ANONYMOUS)
logger = logging.getLogger(__name__)


def serialize(value):
    if isinstance(value, datetime):
        return value.replace(tzinfo=UTC).isoformat() if value.tzinfo is None else value.isoformat()
    if isinstance(value, UUID):
        return str(value)
    raise TypeError(f"Unsupported JSON type: {type(value).__name__}")


def respond(value, status=200):
    return func.HttpResponse(
        json.dumps(value, default=serialize, allow_nan=False),
        status_code=status,
        mimetype="application/json",
        headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"},
    )


def request_body(request):
    if len(request.get_body()) > 32768:
        raise ApiError(413, "REQUEST_TOO_LARGE", "Request body exceeds 32 KB.")
    try:
        value = request.get_json()
    except ValueError as error:
        raise ApiError(400, "INVALID_JSON", "A JSON request body is required.") from error
    if not isinstance(value, dict):
        raise ApiError(400, "INVALID_JSON", "The request body must be an object.")
    return value


def boundary(callback):
    try:
        value, status = callback()
        return respond(value, status)
    except ApiError as error:
        return respond({"error": {"code": error.code, "message": str(error)}}, error.status)
    except ValidationError as error:
        return respond(
            {
                "error": {
                    "code": "VALIDATION_FAILED",
                    "message": "Invalid request fields.",
                    "fields": [list(item["loc"]) for item in error.errors()],
                }
            },
            422,
        )
    except pyodbc.IntegrityError:
        logger.warning("Database rejected a conflicting or inconsistent update.")
        return respond(
            {
                "error": {
                    "code": "CONFLICT",
                    "message": "A unique value or relationship conflicts with existing records.",
                }
            },
            409,
        )
    except Exception:
        logger.exception("Backend request failed.")
        return respond(
            {"error": {"code": "INTERNAL_ERROR", "message": "The backend could not complete this request."}},
            500,
        )


@app.route(route="health/live", methods=["GET"], trigger_arg_name="request")
def health(request: func.HttpRequest):
    return respond({"service": "WaveAlert360", "environment": "development", "liveControl": False})


@app.route(route="v1/{*path}", methods=["GET", "POST", "PUT", "DELETE"], trigger_arg_name="request")
def portal_api(request: func.HttpRequest):
    def execute():
        actor = authenticate(request.headers.get("Authorization", ""))
        path = request.route_params.get("path", "").strip("/")
        needs_body = request.method in ("POST", "PUT") or (
            request.method == "DELETE" and path.startswith("devices/") and path.endswith("/warning-control")
        )
        body = request_body(request) if needs_body else {}
        if request.method == "POST" and path == "access/invite":
            return service.invite_user(actor, body), 201
        return service.handle(request.method, path, body, actor, request.params)

    return boundary(execute)


@app.route(route="device/v1/check-in", methods=["POST"], trigger_arg_name="request")
def device_api(request: func.HttpRequest):
    return boundary(
        lambda: (
            service.device_check_in(request.headers.get("Authorization", ""), request_body(request)),
            200,
        )
    )


@app.timer_trigger(schedule="0 * * * * *", arg_name="timer", run_on_startup=False, use_monitor=True)
@app.queue_output(arg_name="jobs", queue_name="nws-sites", connection="AzureWebJobsStorage")
def schedule_nws(timer: func.TimerRequest, jobs: func.Out[typing.List[str]]):  # noqa: UP006 -- Azure binding requires typing.List.
    if os.environ.get("NWS_ENABLED", "false").lower() != "true":
        return
    jobs.set(nws.scheduled_jobs())


@app.queue_trigger(arg_name="message", queue_name="nws-sites", connection="AzureWebJobsStorage")
def fetch_nws(message: func.QueueMessage):
    job = json.loads(message.get_body())
    site_id = str(UUID(job["siteId"]))
    scheduled = datetime.fromisoformat(job["scheduledAt"])
    if scheduled.tzinfo is None:
        raise ValueError("NWS job is missing its scheduling timezone.")
    nws.process_site(site_id, scheduled)


@app.timer_trigger(schedule="0 15 3 * * *", arg_name="timer", run_on_startup=False, use_monitor=True)
def retain_development_history(timer: func.TimerRequest):
    deleted = 0
    for _ in range(20):
        with transaction() as cursor:
            cursor.execute(
                "DELETE TOP(5000) FROM dbo.NwsRuns WHERE CompletedAt<DATEADD(day,-30,SYSUTCDATETIME())"
            )
            count = cursor.rowcount
        deleted += count
        if count < 5000:
            break
    logger.info("Expired %d development NWS run records; audit events retained.", deleted)
