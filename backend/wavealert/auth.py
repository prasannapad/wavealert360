import os
from dataclasses import dataclass
from functools import lru_cache
from uuid import UUID

import jwt

from wavealert.db import rows, transaction
from wavealert.errors import ApiError


@dataclass(frozen=True)
class Actor:
    user_id: str
    object_id: str
    role: str
    memberships: tuple[tuple[str, str | None], ...] = ()

    def require_admin(self):
        if self.role != "PlatformAdmin":
            raise ApiError(403, "FORBIDDEN", "Platform Admin permission is required.")

    def scope(self, alias: str) -> tuple[str, list[str]]:
        if self.role == "PlatformAdmin":
            return "1=1", []
        clauses, parameters = [], []
        for tenant_id, site_id in self.memberships:
            if site_id:
                clauses.append(f"({alias}.TenantId=? AND {alias}.SiteId=?)")
                parameters.extend((tenant_id, site_id))
            else:
                clauses.append(f"{alias}.TenantId=?")
                parameters.append(tenant_id)
        return "(" + " OR ".join(clauses) + ")" if clauses else "1=0", parameters


@lru_cache(maxsize=1)
def jwks():
    tenant = str(UUID(os.environ["ENTRA_TENANT_ID"]))
    return jwt.PyJWKClient(
        f"https://login.microsoftonline.com/{tenant}/discovery/v2.0/keys",
        cache_jwk_set=True,
        lifespan=3600,
        timeout=10,
    )


def verify_token(authorization: str) -> dict:
    scheme, _, token = authorization.partition(" ")
    if scheme.lower() != "bearer" or not token or len(token) > 16000:
        raise ApiError(401, "AUTHENTICATION_REQUIRED", "A Microsoft API access token is required.")
    tenant = str(UUID(os.environ["ENTRA_TENANT_ID"]))
    try:
        claims = jwt.decode(
            token,
            jwks().get_signing_key_from_jwt(token).key,
            algorithms=["RS256"],
            audience=os.environ["ENTRA_API_CLIENT_ID"],
            issuer=f"https://login.microsoftonline.com/{tenant}/v2.0",
            options={"require": ["exp", "iat", "nbf", "aud", "iss", "tid", "oid"]},
            leeway=30,
        )
        scope = claims.get("scp", "")
        if claims["tid"] != tenant or not isinstance(scope, str) or "access_as_user" not in scope.split():
            raise jwt.InvalidTokenError("Incorrect tenant or delegated scope.")
        if not isinstance(claims["oid"], str):
            raise jwt.InvalidTokenError("Incorrect object ID type.")
        UUID(claims["oid"])
        return claims
    except (jwt.PyJWTError, ValueError) as error:
        raise ApiError(401, "INVALID_TOKEN", "The Microsoft access token is invalid or expired.") from error


def authenticate(authorization: str) -> Actor:
    claims = verify_token(authorization)
    with transaction() as cursor:
        cursor.execute(
            "SELECT UserId, ObjectId, Role FROM dbo.Users WHERE ObjectId=? AND IsEnabled=1",
            claims["oid"],
        )
        user = cursor.fetchone()
        if user is None:
            raise ApiError(
                403, "ACCESS_NOT_ASSIGNED", "Your Microsoft identity has no active WaveAlert access."
            )
        cursor.execute("SELECT TenantId, SiteId FROM dbo.AccessAssignments WHERE UserId=?", user[0])
        memberships = tuple(
            (str(row["TenantId"]).lower(), str(row["SiteId"]).lower() if row["SiteId"] else None)
            for row in rows(cursor)
        )
        return Actor(str(user[0]).lower(), str(user[1]).lower(), user[2], memberships)
