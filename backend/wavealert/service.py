import hashlib
import hmac
import json
import os
import secrets
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import requests

from wavealert.auth import Actor
from wavealert.db import credential, one, rows, transaction
from wavealert.errors import ApiError
from wavealert.models import (
    AccessGrant,
    Acknowledgement,
    Assignment,
    CheckIn,
    DeviceCreate,
    PolicyDraft,
    SiteCreate,
    TenantCreate,
    WarningControlVersion,
    WarningOverride,
)


def identifier(value: str) -> str:
    try:
        return str(UUID(value))
    except ValueError as error:
        raise ApiError(400, "INVALID_ID", "A valid UUID is required.") from error


def audit(cursor, actor: Actor, action: str, details: dict, tenant=None, site=None, device=None):
    cursor.execute(
        """INSERT dbo.AuditEvents(EventId,ActorId,TenantId,SiteId,DeviceId,Action,DetailsJson)
           VALUES(?,?,?,?,?,?,?)""",
        str(uuid4()),
        actor.user_id,
        tenant,
        site,
        device,
        action,
        json.dumps(details),
    )


def get_site(cursor, actor: Actor, site_id: str) -> dict:
    scope, values = actor.scope("s")
    cursor.execute(
        f"SELECT s.SiteId,s.TenantId,s.Name FROM dbo.Sites s WHERE s.SiteId=? AND {scope}",
        site_id,
        *values,
    )
    site = one(cursor)
    if site is None:
        raise ApiError(404, "NOT_FOUND", "Site not found.")
    return site


def get_device(cursor, actor: Actor, device_id: str, *, lock=False) -> dict:
    scope, values = actor.scope("d")
    hint = " WITH(UPDLOCK,HOLDLOCK)" if lock else ""
    cursor.execute(f"SELECT d.* FROM dbo.Devices d{hint} WHERE d.DeviceId=? AND {scope}", device_id, *values)
    device = one(cursor)
    if device is None:
        raise ApiError(404, "NOT_FOUND", "Device not found.")
    return device


def warning_control(cursor, actor, device, method, body):
    def read():
        cursor.execute(
            """SELECT c.Version,c.DeviceVersion,c.Color,c.Reason,c.ExpiresAt,c.UpdatedAt,
                      u.DisplayName AS OperatorName
               FROM dbo.DeviceWarningControl c JOIN dbo.Users u ON c.ChangedBy=u.UserId
               WHERE c.DeviceId=?""",
            device["DeviceId"],
        )
        return one(cursor)

    record = read()
    if method != "GET":
        data = (WarningOverride if method == "PUT" else WarningControlVersion).model_validate(body)
        if data.expectedDeviceVersion != device["Version"] or data.expectedVersion != (
            record["Version"] if record else 0
        ):
            raise ApiError(409, "VERSION_CONFLICT", "The device or override changed. Reload before saving.")
        if method == "PUT":
            if not device["SiteId"]:
                raise ApiError(409, "ASSIGNMENT_REQUIRED", "Assign this device to a coastal site first.")
            try:
                expires = data.expiresAt.astimezone(UTC)
            except OverflowError as error:
                raise ApiError(400, "INVALID_EXPIRY", "Use a valid future end time.") from error
            if expires <= datetime.now(UTC):
                raise ApiError(400, "INVALID_EXPIRY", "The override end time must be in the future.")
            values = (data.color, data.reason, expires.replace(tzinfo=None))
        else:
            if not record or record["Color"] is None or record["DeviceVersion"] != device["Version"]:
                raise ApiError(409, "NO_OVERRIDE", "This device has no override to end.")
            values = (None, None, None)
        version = data.expectedVersion + 1
        if record:
            cursor.execute(
                """UPDATE dbo.DeviceWarningControl SET Version=?,DeviceVersion=?,Color=?,Reason=?,
                   ExpiresAt=?,ChangedBy=?,UpdatedAt=SYSUTCDATETIME() WHERE DeviceId=?""",
                version,
                device["Version"],
                *values,
                actor.user_id,
                device["DeviceId"],
            )
        else:
            cursor.execute(
                """INSERT dbo.DeviceWarningControl(Version,DeviceVersion,Color,Reason,ExpiresAt,ChangedBy,DeviceId)
                   VALUES(?,?,?,?,?,?,?)""",
                version,
                device["Version"],
                *values,
                actor.user_id,
                device["DeviceId"],
            )
        audit(
            cursor,
            actor,
            "SOFTWARE_OVERRIDE_SAVED" if method == "PUT" else "SOFTWARE_OVERRIDE_ENDED",
            {
                "version": version,
                "color": values[0],
                "reason": values[1],
                "expiresAt": values[2].isoformat() + "Z" if values[2] else None,
                "hardwareCommandSent": False,
            },
            device["TenantId"],
            device["SiteId"],
            device["DeviceId"],
        )
        record = read()
        if record is None:
            raise RuntimeError("The saved software warning control could not be read.")
    state = "AUTOMATIC"
    override = None
    if record and record["Color"] is not None:
        if record["DeviceVersion"] != device["Version"]:
            state = "ASSIGNMENT_CHANGED"
        elif record["ExpiresAt"].replace(tzinfo=UTC) <= datetime.now(UTC):
            state = "EXPIRED"
        else:
            state = "OPERATOR"
            override = {
                "color": record["Color"],
                "reason": record["Reason"],
                "expiresAt": record["ExpiresAt"],
                "operator": record["OperatorName"],
            }
    return {
        "version": record["Version"] if record else 0,
        "deviceVersion": device["Version"],
        "mode": state,
        "override": override,
        "automaticColor": None,
        "automaticReason": "NWS-to-color rules are not active. No automatic color is available.",
        "hardwareControlEnabled": False,
    }


def pagination(params) -> tuple[int, int]:
    try:
        limit, offset = int(params.get("limit", 100)), int(params.get("offset", 0))
    except (ValueError, TypeError) as error:
        raise ApiError(400, "INVALID_PAGE", "limit and offset must be integers.") from error
    if not 1 <= limit <= 200 or not 0 <= offset <= 1000000:
        raise ApiError(400, "INVALID_PAGE", "Use limit 1–200 and offset 0–1000000.")
    return limit, offset


def grant_access(cursor, actor, data: AccessGrant):
    if data.role == "Operator":
        if data.tenantId is None:
            raise ApiError(400, "TENANT_REQUIRED", "Operators require a tenant assignment.")
        cursor.execute("SELECT TenantId FROM dbo.Tenants WHERE TenantId=?", str(data.tenantId))
        if cursor.fetchone() is None:
            raise ApiError(404, "NOT_FOUND", "Tenant not found.")
        if data.siteId:
            site = get_site(cursor, actor, str(data.siteId))
            if str(site["TenantId"]).lower() != str(data.tenantId):
                raise ApiError(400, "INVALID_SCOPE", "The site belongs to a different tenant.")
    elif data.tenantId or data.siteId:
        raise ApiError(400, "INVALID_SCOPE", "Platform Admin is a global role.")
    if str(data.objectId) == actor.object_id and data.role != "PlatformAdmin":
        raise ApiError(409, "SELF_DEMOTION", "You cannot remove your own Platform Admin role.")
    cursor.execute(
        "SELECT UserId,Role FROM dbo.Users WITH(UPDLOCK,HOLDLOCK) WHERE ObjectId=?", str(data.objectId)
    )
    existing = cursor.fetchone()
    user_id = str(existing[0]) if existing else str(uuid4())
    if existing:
        cursor.execute(
            "UPDATE dbo.Users SET DisplayName=?,Role=?,IsEnabled=1 WHERE UserId=?",
            data.displayName,
            data.role,
            user_id,
        )
        if existing[1] != data.role:
            cursor.execute("DELETE dbo.AccessAssignments WHERE UserId=?", user_id)
    else:
        cursor.execute(
            "INSERT dbo.Users(UserId,ObjectId,DisplayName,Role) VALUES(?,?,?,?)",
            user_id,
            str(data.objectId),
            data.displayName,
            data.role,
        )
    if data.role == "Operator":
        site_id = str(data.siteId) if data.siteId else None
        cursor.execute(
            """SELECT AccessId FROM dbo.AccessAssignments WHERE UserId=? AND TenantId=?
               AND (SiteId=? OR (SiteId IS NULL AND ? IS NULL))""",
            user_id,
            str(data.tenantId),
            site_id,
            site_id,
        )
        if cursor.fetchone() is None:
            cursor.execute(
                "INSERT dbo.AccessAssignments(AccessId,UserId,TenantId,SiteId) VALUES(?,?,?,?)",
                str(uuid4()),
                user_id,
                str(data.tenantId),
                site_id,
            )
    audit(
        cursor,
        actor,
        "ACCESS_GRANTED",
        {"objectId": str(data.objectId), "role": data.role},
        str(data.tenantId) if data.tenantId else None,
        str(data.siteId) if data.siteId else None,
    )
    return {"userId": user_id, "role": data.role}


def handle(method: str, path: str, body: dict, actor: Actor, params) -> tuple[dict | list, int]:
    parts = path.strip("/").split("/")
    limit, offset = pagination(params)
    if method == "GET" and parts == ["me"]:
        return {
            "userId": actor.user_id,
            "role": actor.role,
            "memberships": [{"tenantId": t, "siteId": s} for t, s in actor.memberships],
            "capabilities": {"liveControl": False, "policyActivation": False, "commissioningOnly": True},
        }, 200
    with transaction() as cursor:
        if parts == ["tenants"]:
            if method == "GET":
                if actor.role == "PlatformAdmin":
                    where, values = "1=1", []
                else:
                    ids = sorted({tenant for tenant, _ in actor.memberships})
                    where = f"TenantId IN ({','.join('?' for _ in ids)})" if ids else "1=0"
                    values = ids
                cursor.execute(
                    f"""SELECT TenantId AS tenantId,Name AS name,CreatedAt AS createdAt
                        FROM dbo.Tenants WHERE {where}
                        ORDER BY TenantId OFFSET ? ROWS FETCH NEXT ? ROWS ONLY""",
                    *values,
                    offset,
                    limit,
                )
                return rows(cursor), 200
            if method == "POST":
                actor.require_admin()
                data = TenantCreate.model_validate(body)
                tenant_id = str(uuid4())
                cursor.execute("INSERT dbo.Tenants(TenantId,Name) VALUES(?,?)", tenant_id, data.name)
                audit(cursor, actor, "TENANT_CREATED", {"name": data.name}, tenant=tenant_id)
                return {"tenantId": tenant_id, "name": data.name}, 201

        if parts == ["sites"]:
            if method == "GET":
                scope, values = actor.scope("s")
                if params.get("tenantId"):
                    scope += " AND s.TenantId=?"
                    values.append(identifier(params["tenantId"]))
                cursor.execute(
                    f"""SELECT s.SiteId AS siteId,s.TenantId AS tenantId,s.Name AS name,
                        s.Latitude AS latitude,s.Longitude AS longitude,
                        st.SourceStatus AS sourceStatus,st.LastAttemptAt AS lastAttemptAt,
                        st.LastSuccessAt AS lastSuccessAt,st.WarningDecision AS warningDecision,
                        st.AlertsJson AS alertsJson,st.ErrorCode AS errorCode,
                        CASE WHEN st.LastSuccessAt>DATEADD(second,-180,SYSUTCDATETIME())
                             AND st.SourceStatus='OK' THEN 'FRESH' ELSE 'STALE_OR_UNAVAILABLE' END AS sourceFreshness
                        FROM dbo.Sites s JOIN dbo.SiteState st ON s.SiteId=st.SiteId
                        WHERE {scope} ORDER BY s.SiteId OFFSET ? ROWS FETCH NEXT ? ROWS ONLY""",
                    *values,
                    offset,
                    limit,
                )
                return rows(cursor), 200
            if method == "POST":
                actor.require_admin()
                data = SiteCreate.model_validate(body)
                site_id = str(uuid4())
                cursor.execute(
                    "INSERT dbo.Sites(SiteId,TenantId,Name,Latitude,Longitude) VALUES(?,?,?,?,?)",
                    site_id,
                    str(data.tenantId),
                    data.name,
                    data.latitude,
                    data.longitude,
                )
                cursor.execute("INSERT dbo.SiteState(SiteId) VALUES(?)", site_id)
                audit(cursor, actor, "SITE_CREATED", {"name": data.name}, str(data.tenantId), site_id)
                return {"siteId": site_id}, 201

        if len(parts) == 3 and parts[0] == "sites" and parts[2] in ("history", "policy"):
            site_id = identifier(parts[1])
            site = get_site(cursor, actor, site_id)
            if parts[2] == "history" and method == "GET":
                cursor.execute(
                    """SELECT RunId AS runId,ScheduledAt AS scheduledAt,CompletedAt AS completedAt,
                       Status AS status,ErrorCode AS errorCode FROM dbo.NwsRuns WHERE SiteId=?
                       ORDER BY ScheduledAt DESC OFFSET ? ROWS FETCH NEXT ? ROWS ONLY""",
                    site_id,
                    offset,
                    limit,
                )
                return rows(cursor), 200
            if parts[2] == "policy":
                if method == "GET":
                    cursor.execute(
                        "SELECT Version AS version,Status AS status,DocumentJson AS documentJson FROM dbo.Policies WHERE SiteId=?",
                        site_id,
                    )
                    return one(cursor) or {
                        "version": 0,
                        "status": "NOT_CONFIGURED",
                        "documentJson": "{}",
                    }, 200
                if method == "PUT":
                    actor.require_admin()
                    data = PolicyDraft.model_validate(body)
                    document = json.dumps(data.document, allow_nan=False)
                    if len(document) > 16000:
                        raise ApiError(413, "POLICY_TOO_LARGE", "Draft policy exceeds 16000 characters.")
                    cursor.execute(
                        "SELECT Version FROM dbo.Policies WITH(UPDLOCK,HOLDLOCK) WHERE SiteId=?", site_id
                    )
                    current = cursor.fetchone()
                    if (current[0] if current else 0) != data.expectedVersion:
                        raise ApiError(
                            409, "VERSION_CONFLICT", "The policy changed; reload it before saving."
                        )
                    version = data.expectedVersion + 1
                    if current:
                        cursor.execute(
                            "UPDATE dbo.Policies SET Version=?,DocumentJson=?,UpdatedAt=SYSUTCDATETIME() WHERE SiteId=?",
                            version,
                            document,
                            site_id,
                        )
                    else:
                        cursor.execute(
                            "INSERT dbo.Policies(SiteId,Version,DocumentJson) VALUES(?,?,?)",
                            site_id,
                            version,
                            document,
                        )
                    audit(
                        cursor, actor, "POLICY_DRAFT_SAVED", {"version": version}, site["TenantId"], site_id
                    )
                    return {"version": version, "status": "DRAFT", "active": False}, 200

        if parts == ["devices"]:
            if method == "GET":
                scope, values = actor.scope("d")
                if params.get("siteId"):
                    scope += " AND d.SiteId=?"
                    values.append(identifier(params["siteId"]))
                cursor.execute(
                    f"""SELECT d.DeviceId AS deviceId,d.UnitId AS unitId,d.ManufacturerSerial AS manufacturerSerial,
                        d.FactoryMac AS factoryMac,d.TenantId AS tenantId,d.SiteId AS siteId,
                        d.Position AS position,d.Version AS version,
                        st.LastSeenAt AS lastSeenAt,st.FirmwareVersion AS firmwareVersion,
                        st.AppliedVersion AS appliedVersion,st.ReportedMode AS reportedMode,
                        st.OutputsJson AS outputsJson,st.FaultsJson AS faultsJson,
                        CASE WHEN st.LastSeenAt IS NULL THEN 'NEVER_CONNECTED'
                             WHEN st.LastSeenAt>DATEADD(second,-180,SYSUTCDATETIME()) THEN 'ONLINE'
                             ELSE 'OFFLINE' END AS connectivity,
                        'COMMISSIONING' AS desiredMode,d.Version AS desiredVersion
                        FROM dbo.Devices d JOIN dbo.DeviceState st ON d.DeviceId=st.DeviceId
                        WHERE {scope} ORDER BY d.DeviceId OFFSET ? ROWS FETCH NEXT ? ROWS ONLY""",
                    *values,
                    offset,
                    limit,
                )
                return rows(cursor), 200
            if method == "POST":
                actor.require_admin()
                data = DeviceCreate.model_validate(body)
                device_id = str(uuid4())
                cursor.execute("SELECT NEXT VALUE FOR dbo.UnitNumbers")
                unit_id = f"WA360-{cursor.fetchone()[0]:06d}"
                cursor.execute(
                    "INSERT dbo.Devices(DeviceId,UnitId,ManufacturerSerial,FactoryMac) VALUES(?,?,?,?)",
                    device_id,
                    unit_id,
                    data.manufacturerSerial,
                    data.factoryMac,
                )
                cursor.execute("INSERT dbo.DeviceState(DeviceId) VALUES(?)", device_id)
                audit(cursor, actor, "DEVICE_REGISTERED", {"unitId": unit_id}, device=device_id)
                return {"deviceId": device_id, "unitId": unit_id, "mode": "COMMISSIONING"}, 201

        if len(parts) == 3 and parts[0] == "devices":
            device_id = identifier(parts[1])
            device = get_device(cursor, actor, device_id, lock=parts[2] == "warning-control")
            if parts[2] == "warning-control" and method in ("GET", "PUT", "DELETE"):
                return warning_control(cursor, actor, device, method, body), 200
            if parts[2] == "history" and method == "GET":
                actor.require_admin()
                cursor.execute(
                    """SELECT a.AssignmentId AS assignmentId,t.Name AS tenant,s.Name AS site,
                       a.Position AS position,a.StartedAt AS startedAt,a.EndedAt AS endedAt
                       FROM dbo.DeviceAssignments a JOIN dbo.Tenants t ON a.TenantId=t.TenantId
                       JOIN dbo.Sites s ON a.SiteId=s.SiteId WHERE a.DeviceId=?
                       ORDER BY a.StartedAt DESC OFFSET ? ROWS FETCH NEXT ? ROWS ONLY""",
                    device_id,
                    offset,
                    limit,
                )
                return rows(cursor), 200
            if parts[2] == "assignment" and method == "PUT":
                actor.require_admin()
                data = Assignment.model_validate(body)
                site = get_site(cursor, actor, str(data.siteId)) if data.siteId else None
                tenant_id = site["TenantId"] if site else None
                site_id = str(data.siteId) if data.siteId else None
                cursor.execute(
                    """UPDATE dbo.Devices SET TenantId=?,SiteId=?,Position=?,Version=Version+1
                       WHERE DeviceId=? AND Version=?""",
                    tenant_id,
                    site_id,
                    data.position,
                    device_id,
                    data.expectedVersion,
                )
                if cursor.rowcount != 1:
                    raise ApiError(409, "VERSION_CONFLICT", "The device changed; reload before assigning it.")
                cursor.execute(
                    "UPDATE dbo.DeviceAssignments SET EndedAt=SYSUTCDATETIME() WHERE DeviceId=? AND EndedAt IS NULL",
                    device_id,
                )
                if site:
                    cursor.execute(
                        """INSERT dbo.DeviceAssignments(AssignmentId,DeviceId,TenantId,SiteId,Position,ActorId)
                           VALUES(?,?,?,?,?,?)""",
                        str(uuid4()),
                        device_id,
                        tenant_id,
                        site_id,
                        data.position,
                        actor.user_id,
                    )
                audit(
                    cursor,
                    actor,
                    "DEVICE_ASSIGNED",
                    {"position": data.position},
                    tenant_id,
                    site_id,
                    device_id,
                )
                return {"version": data.expectedVersion + 1, "mode": "COMMISSIONING"}, 200
            if parts[2] == "credentials" and method == "POST":
                actor.require_admin()
                secret = secrets.token_urlsafe(48)
                credential_id = str(uuid4())
                cursor.execute(
                    "UPDATE dbo.DeviceCredentials SET RevokedAt=SYSUTCDATETIME() WHERE DeviceId=? AND RevokedAt IS NULL",
                    device_id,
                )
                cursor.execute(
                    "INSERT dbo.DeviceCredentials(CredentialId,DeviceId,SecretHash) VALUES(?,?,?)",
                    credential_id,
                    device_id,
                    hashlib.sha256(secret.encode()).hexdigest(),
                )
                audit(cursor, actor, "DEVICE_CREDENTIAL_ROTATED", {}, device=device_id)
                return {
                    "deviceId": device_id,
                    "credential": f"{credential_id}.{secret}",
                    "showOnce": True,
                }, 201
            if parts[2] == "credentials" and method == "DELETE":
                actor.require_admin()
                cursor.execute(
                    "UPDATE dbo.DeviceCredentials SET RevokedAt=SYSUTCDATETIME() WHERE DeviceId=? AND RevokedAt IS NULL",
                    device_id,
                )
                audit(cursor, actor, "DEVICE_CREDENTIAL_REVOKED", {}, device=device_id)
                return {"revoked": True}, 200
            if parts[2] == "acknowledgements" and method == "POST":
                data = Acknowledgement.model_validate(body)
                audit(
                    cursor,
                    actor,
                    "FAULT_ACKNOWLEDGED",
                    {"reason": data.reason},
                    device["TenantId"],
                    device["SiteId"],
                    device_id,
                )
                return {"acknowledged": True, "hardwareFaultCleared": False}, 201
            if parts[2] in ("tests", "overrides") and method == "POST":
                raise ApiError(
                    409, "LIVE_CONTROL_DISABLED", "Live control is disabled in this development backend."
                )

        if parts == ["access"]:
            actor.require_admin()
            if method == "GET":
                cursor.execute(
                    """SELECT u.UserId AS userId,u.ObjectId AS objectId,u.DisplayName AS displayName,
                       u.Role AS role,u.IsEnabled AS isEnabled,a.AccessId AS accessId,
                       a.TenantId AS tenantId,a.SiteId AS siteId
                       FROM dbo.Users u LEFT JOIN dbo.AccessAssignments a ON u.UserId=a.UserId
                       ORDER BY u.UserId OFFSET ? ROWS FETCH NEXT ? ROWS ONLY""",
                    offset,
                    limit,
                )
                return rows(cursor), 200
            if method == "POST":
                return grant_access(cursor, actor, AccessGrant.model_validate(body)), 201
        if len(parts) == 2 and parts[0] == "access" and method == "DELETE":
            actor.require_admin()
            access_id = identifier(parts[1])
            cursor.execute("SELECT UserId FROM dbo.AccessAssignments WHERE AccessId=?", access_id)
            if cursor.fetchone() is None:
                raise ApiError(404, "NOT_FOUND", "Access assignment not found.")
            cursor.execute("DELETE dbo.AccessAssignments WHERE AccessId=?", access_id)
            audit(cursor, actor, "ACCESS_REVOKED", {"accessId": access_id})
            return {"revoked": True}, 200
        if len(parts) == 3 and parts[0] == "users" and parts[2] == "disable" and method == "POST":
            actor.require_admin()
            user_id = identifier(parts[1])
            if user_id == actor.user_id:
                raise ApiError(409, "SELF_DISABLE", "You cannot disable your own account.")
            cursor.execute("UPDATE dbo.Users SET IsEnabled=0 WHERE UserId=?", user_id)
            if cursor.rowcount != 1:
                raise ApiError(404, "NOT_FOUND", "User not found.")
            audit(cursor, actor, "USER_DISABLED", {"userId": user_id})
            return {"disabled": True}, 200
        if parts == ["audit"] and method == "GET":
            actor.require_admin()
            cursor.execute(
                """SELECT EventId AS eventId,OccurredAt AS occurredAt,Action AS action,
                   ActorId AS actorId,TenantId AS tenantId,SiteId AS siteId,DeviceId AS deviceId,
                   DetailsJson AS detailsJson FROM dbo.AuditEvents
                   ORDER BY OccurredAt DESC OFFSET ? ROWS FETCH NEXT ? ROWS ONLY""",
                offset,
                limit,
            )
            return rows(cursor), 200
        if parts == ["admin", "health"] and method == "GET":
            actor.require_admin()
            cursor.execute("SELECT MAX(CompletedAt) AS lastNwsRunAt FROM dbo.NwsRuns")
            return {"database": "OK", "liveControl": False, "lastNwsRunAt": cursor.fetchone()[0]}, 200
    raise ApiError(404, "NOT_FOUND", "Endpoint not found.")


def device_check_in(authorization: str, body: dict) -> dict:
    scheme, _, value = authorization.partition(" ")
    credential_id, separator, secret = value.partition(".")
    if scheme.lower() != "bearer" or not separator or not 32 <= len(secret) <= 128:
        raise ApiError(401, "DEVICE_AUTH_REQUIRED", "A valid device credential is required.")
    try:
        credential_id = str(UUID(credential_id))
    except ValueError as error:
        raise ApiError(401, "INVALID_CREDENTIAL", "The device credential is invalid.") from error
    data = CheckIn.model_validate(body)
    with transaction() as cursor:
        cursor.execute(
            """SELECT c.SecretHash,d.DeviceId,d.UnitId,d.SiteId,d.Version
               FROM dbo.DeviceCredentials c JOIN dbo.Devices d ON c.DeviceId=d.DeviceId
               WHERE c.CredentialId=? AND c.RevokedAt IS NULL""",
            credential_id,
        )
        device = cursor.fetchone()
        if device is None or not hmac.compare_digest(device[0], hashlib.sha256(secret.encode()).hexdigest()):
            raise ApiError(401, "INVALID_CREDENTIAL", "The device credential is invalid or revoked.")
        cursor.execute(
            """UPDATE dbo.DeviceState SET LastSeenAt=SYSUTCDATETIME(),BootId=?,FirmwareVersion=?,
               AppliedVersion=?,ReportedMode=?,OutputsJson=?,FaultsJson=? WHERE DeviceId=?""",
            str(data.bootId),
            data.firmwareVersion,
            data.appliedVersion,
            data.reportedMode,
            data.outputs.model_dump_json(),
            json.dumps(data.faults),
            device[1],
        )
        now = datetime.now(UTC)
        return {
            "deviceId": str(device[1]).lower(),
            "unitId": device[2],
            "siteId": str(device[3]).lower() if device[3] else None,
            "serverTime": now.isoformat(),
            "configurationVersion": device[4],
            "desiredState": {
                "version": device[4],
                "mode": "COMMISSIONING",
                "warning": None,
                "outputs": {"red": False, "yellow": False, "green": False},
                "reason": "Development backend; operational warning control is not enabled.",
                "validUntil": (now + timedelta(seconds=120)).isoformat(),
            },
            "nextCheckInSeconds": 60,
        }


def invite_user(actor: Actor, body: dict) -> dict:
    actor.require_admin()
    email = body.get("email", "")
    if (
        not isinstance(email, str)
        or len(email) > 254
        or email.count("@") != 1
        or any(c.isspace() for c in email)
    ):
        raise ApiError(400, "INVALID_EMAIL", "A valid invitation email address is required.")
    candidate = {key: value for key, value in body.items() if key != "email"}
    candidate["objectId"] = str(uuid4())
    data = AccessGrant.model_validate(candidate)
    # Validate scope before sending an external invitation.
    with transaction() as cursor:
        if data.role != "Operator" or not data.tenantId:
            raise ApiError(400, "INVALID_SCOPE", "Portal invitations are for tenant-scoped Operators.")
        cursor.execute("SELECT TenantId FROM dbo.Tenants WHERE TenantId=?", str(data.tenantId))
        if cursor.fetchone() is None:
            raise ApiError(404, "NOT_FOUND", "Tenant not found.")
        if data.siteId:
            site = get_site(cursor, actor, str(data.siteId))
            if str(site["TenantId"]).lower() != str(data.tenantId):
                raise ApiError(400, "INVALID_SCOPE", "The site belongs to a different tenant.")
    token = credential.get_token("https://graph.microsoft.com/.default").token
    response = requests.post(
        "https://graph.microsoft.com/v1.0/invitations",
        headers={"Authorization": f"Bearer {token}"},
        json={
            "invitedUserEmailAddress": email,
            "invitedUserDisplayName": data.displayName,
            "inviteRedirectUrl": os.environ["PORTAL_URL"],
            "sendInvitationMessage": True,
        },
        timeout=(5, 20),
    )
    if response.status_code != 201:
        raise ApiError(
            502, "INVITATION_FAILED", f"Microsoft rejected the invitation (HTTP {response.status_code})."
        )
    invited = response.json()
    data = data.model_copy(update={"objectId": UUID(invited["invitedUser"]["id"])})
    with transaction() as cursor:
        result = grant_access(cursor, actor, data)
        audit(cursor, actor, "OPERATOR_INVITED", {"objectId": str(data.objectId)}, str(data.tenantId))
    return {**result, "invitationStatus": invited["status"]}
