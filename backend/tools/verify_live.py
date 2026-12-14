import argparse
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from uuid import uuid4

import requests

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from admin_db import transaction  # noqa: E402

from wavealert import service  # noqa: E402
from wavealert.auth import Actor  # noqa: E402


def cli_token(resource):
    result = subprocess.run(
        [
            "az.cmd",
            "account",
            "get-access-token",
            "--resource",
            resource,
            "--output",
            "json",
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    return json.loads(result.stdout)["accessToken"]


def verify(environment):
    base = environment["apiUrl"]
    os.environ["SQL_SERVER"] = environment["sqlServer"] + ".database.windows.net"
    os.environ["SQL_DATABASE"] = environment["database"]
    token = cli_token(f"api://{environment['apiClientId']}")
    headers = {"Authorization": f"Bearer {token}"}

    def api(path, method="GET", body=None, expected=200):
        response = requests.request(method, f"{base}/api/v1/{path}", json=body, headers=headers, timeout=90)
        if response.status_code != expected:
            raise RuntimeError(
                f"{method} {path}: expected {expected}, received {response.status_code}: {response.text[:500]}"
            )
        return response.json()

    for path in ("tenants", "sites", "devices", "access", "audit"):
        assert requests.get(f"{base}/api/v1/{path}", timeout=90).status_code == 401
    assert requests.post(f"{base}/api/device/v1/check-in", json={}, timeout=90).status_code == 401
    arm_token = cli_token("https://management.azure.com/")
    assert (
        requests.get(
            f"{base}/api/v1/me",
            headers={"Authorization": f"Bearer {arm_token}"},
            timeout=90,
        ).status_code
        == 401
    )
    for origin in (environment["portalUrl"], "https://untrusted.example"):
        preflight = requests.options(
            f"{base}/api/v1/devices",
            headers={
                "Origin": origin,
                "Access-Control-Request-Method": "POST",
                "Access-Control-Request-Headers": "authorization,content-type",
            },
            timeout=30,
        )
        if origin == environment["portalUrl"]:
            assert preflight.status_code in (200, 204)
            assert preflight.headers.get("Access-Control-Allow-Origin") == origin
        else:
            assert preflight.headers.get("Access-Control-Allow-Origin") != origin
    me = api("me")
    assert me["role"] == "PlatformAdmin"
    assert me["capabilities"]["liveControl"] is False
    assert api("admin/health")["database"] == "OK"
    print(
        "Verified Microsoft API authentication, administrator access, SQL connectivity, and unauthenticated denials."
    )

    name = "WaveAlert360 Sandbox (not a customer)"
    tenant = next((t for t in api("tenants") if t["name"] == name), None)
    if tenant is None:
        tenant = api("tenants", "POST", {"name": name}, 201)
    site_name = "Cowell Ranch reference - DEVELOPMENT ONLY"
    site = next(
        (
            s
            for s in api("sites")
            if s["name"] == site_name and s["tenantId"].lower() == tenant["tenantId"].lower()
        ),
        None,
    )
    if site is None:
        site = api(
            "sites",
            "POST",
            {
                "tenantId": tenant["tenantId"],
                "name": site_name,
                "latitude": 37.4218,
                "longitude": -122.4355,
            },
            201,
        )
    site_id = site["siteId"].lower()
    factory_mac = "02:00:00:36:00:01"
    device = next((d for d in api("devices") if d["factoryMac"] == factory_mac), None)
    if device is None:
        device = api(
            "devices",
            "POST",
            {"factoryMac": factory_mac, "manufacturerSerial": "SIMULATED-NOT-HARDWARE"},
            201,
        )
    device_id = device["deviceId"].lower()
    device = next(d for d in api("devices") if d["deviceId"].lower() == device_id)
    version = device["version"]
    assignment = {
        "siteId": site_id,
        "position": "API SIMULATION - no physical unit",
        "expectedVersion": version,
    }
    api(f"devices/{device_id}/assignment", "PUT", assignment)
    api(f"devices/{device_id}/assignment", "PUT", assignment, 409)
    api(f"devices/{device_id}/tests", "POST", {}, 409)
    draft = api(f"sites/{site_id}/policy")
    api(
        f"sites/{site_id}/policy",
        "PUT",
        {
            "expectedVersion": draft["version"],
            "document": {"note": "Draft only; no hazard-to-light mapping approved."},
        },
    )

    body = {
        "bootId": str(uuid4()),
        "firmwareVersion": "SIMULATED-API-VERIFICATION",
        "reportedMode": "COMMISSIONING",
        "outputs": {"red": False, "yellow": False, "green": False},
        "appliedVersion": version + 1,
    }

    def check_in(secret, expected):
        response = requests.post(
            f"{base}/api/device/v1/check-in",
            json=body,
            headers={"Authorization": f"Bearer {secret}"},
            timeout=90,
        )
        assert response.status_code == expected, f"Device check-in returned {response.status_code}"
        if expected == 200:
            desired = response.json()["desiredState"]
            assert desired["mode"] == "COMMISSIONING"
            assert not any(desired["outputs"].values())

    first = api(f"devices/{device_id}/credentials", "POST", {}, 201)["credential"]
    check_in(first, 200)
    second = api(f"devices/{device_id}/credentials", "POST", {}, 201)["credential"]
    check_in(first, 401)
    check_in(second, 200)
    api(f"devices/{device_id}/credentials", "DELETE")
    check_in(second, 401)
    print(
        "Verified registration, assignment concurrency, draft policies, credential rotation/revocation, and commissioning-only instructions."
    )

    # Exercise the actual scoped SQL queries without creating fictitious Entra accounts.
    original = service.transaction
    try:
        service.transaction = transaction
        allowed = Actor(
            me["userId"], environment["adminObjectId"], "Operator", ((tenant["tenantId"].lower(), site_id),)
        )
        denied = Actor(me["userId"], environment["adminObjectId"], "Operator", ((str(uuid4()), None),))
        wrong_site = Actor(
            me["userId"],
            environment["adminObjectId"],
            "Operator",
            ((tenant["tenantId"].lower(), str(uuid4())),),
        )
        assert any(
            str(d["deviceId"]).lower() == device_id
            for d in service.handle("GET", "devices", {}, allowed, {})[0]
        )
        assert service.handle("GET", "devices", {}, denied, {})[0] == []
        assert service.handle("GET", "sites", {}, denied, {})[0] == []
        assert service.handle("GET", "devices", {}, wrong_site, {})[0] == []
        with transaction() as cursor:
            cursor.execute(
                "UPDATE dbo.DeviceState SET LastSeenAt=DATEADD(minute,-10,SYSUTCDATETIME()) WHERE DeviceId=?",
                (device_id,),
            )
    finally:
        service.transaction = original
    device = next(d for d in api("devices") if d["deviceId"].lower() == device_id)
    assert device["connectivity"] == "OFFLINE"
    print(
        "Verified tenant/site isolation against Azure SQL and stale/offline display. Simulated credentials have been revoked."
    )

    deadline = time.monotonic() + 240
    while time.monotonic() < deadline:
        site = next(s for s in api("sites") if s["siteId"].lower() == site_id)
        if site["sourceStatus"] == "OK" and site["sourceFreshness"] == "FRESH":
            assert site["warningDecision"] == "REVIEW_REQUIRED"
            print(
                "Verified live NWS retrieval, evidence persistence and review-required/non-operational site state."
            )
            break
        if site["sourceStatus"] == "ERROR":
            raise RuntimeError(f"NWS worker failed: {site['errorCode']}")
        time.sleep(15)
    else:
        raise RuntimeError("NWS worker did not produce a fresh observation within four minutes.")
    print(f"Portal ready: {environment['portalUrl']}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--environment", required=True, type=Path)
    args = parser.parse_args()
    verify(json.loads(args.environment.read_text(encoding="utf-8-sig")))
