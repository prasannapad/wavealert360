import time
from unittest.mock import Mock
from uuid import uuid4

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa

from wavealert import auth
from wavealert.errors import ApiError


@pytest.fixture
def signing(monkeypatch):
    tenant, audience = str(uuid4()), str(uuid4())
    monkeypatch.setenv("ENTRA_TENANT_ID", tenant)
    monkeypatch.setenv("ENTRA_API_CLIENT_ID", audience)
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    client = Mock()
    client.get_signing_key_from_jwt.return_value.key = key.public_key()
    monkeypatch.setattr(auth, "jwks", lambda: client)
    now = int(time.time())
    claims = {
        "iss": f"https://login.microsoftonline.com/{tenant}/v2.0",
        "tid": tenant,
        "aud": audience,
        "oid": str(uuid4()),
        "iat": now,
        "nbf": now,
        "exp": now + 300,
        "scp": "access_as_user",
    }
    return key, claims


def test_valid_access_token(signing):
    key, claims = signing
    result = auth.verify_token("Bearer " + jwt.encode(claims, key, algorithm="RS256"))
    assert result["oid"] == claims["oid"]


@pytest.mark.parametrize(
    "changes",
    [
        {"aud": "https://management.azure.com/"},
        {"iss": "https://attacker.example/"},
        {"tid": str(uuid4())},
        {"scp": "unrelated"},
        {"exp": 1},
        {"oid": "not-a-uuid"},
        {"oid": None},
        {"oid": 1},
        {"scp": None},
        {"scp": ["access_as_user"]},
        {"iat": None},
        {"nbf": []},
        {"exp": {}},
        {"iat": float("inf")},
        {"nbf": int(time.time()) + 600},
        {"iat": int(time.time()) + 600},
    ],
)
def test_rejects_wrong_identity_scope_or_expiry(signing, changes):
    key, claims = signing
    claims.update(changes)
    with pytest.raises(ApiError) as caught:
        auth.verify_token("Bearer " + jwt.encode(claims, key, algorithm="RS256"))
    assert caught.value.status == 401


def test_rejects_forged_signature(signing):
    _, claims = signing
    attacker_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    with pytest.raises(ApiError):
        auth.verify_token("Bearer " + jwt.encode(claims, attacker_key, algorithm="RS256"))


def test_unassigned_operator_has_no_scope():
    actor = auth.Actor("u", "o", "Operator")
    assert actor.scope("d") == ("1=0", [])
    with pytest.raises(ApiError) as caught:
        actor.require_admin()
    assert caught.value.status == 403


def test_site_and_tenant_assignments_are_conjoined():
    actor = auth.Actor("u", "o", "Operator", (("tenant-a", "site-a"), ("tenant-b", None)))
    predicate, values = actor.scope("d")
    assert "(d.TenantId=? AND d.SiteId=?)" in predicate
    assert values == ["tenant-a", "site-a", "tenant-b"]


@pytest.mark.parametrize("header", ["", "Basic test", "Bearer ", "Bearer " + "x" * 16001])
def test_missing_or_unbounded_bearer_values_never_reach_key_lookup(header):
    with pytest.raises(ApiError) as caught:
        auth.verify_token(header)
    assert caught.value.code == "AUTHENTICATION_REQUIRED"


@pytest.mark.parametrize("missing", ["exp", "iat", "nbf", "aud", "iss", "tid", "oid"])
def test_all_required_claims_are_enforced(signing, missing):
    key, claims = signing
    claims.pop(missing)
    with pytest.raises(ApiError) as caught:
        auth.verify_token("Bearer " + jwt.encode(claims, key, algorithm="RS256"))
    assert caught.value.code == "INVALID_TOKEN"


def test_unsigned_tokens_are_never_accepted(signing):
    _, claims = signing
    with pytest.raises(ApiError):
        auth.verify_token("Bearer " + jwt.encode(claims, key="", algorithm="none"))


def test_jwks_is_tenant_specific_cached_and_bounded(monkeypatch):
    tenant = str(uuid4())
    monkeypatch.setenv("ENTRA_TENANT_ID", tenant)
    client = Mock()
    monkeypatch.setattr(auth.jwt, "PyJWKClient", client)
    auth.jwks.cache_clear()
    try:
        assert auth.jwks() is auth.jwks()
        client.assert_called_once_with(
            f"https://login.microsoftonline.com/{tenant}/discovery/v2.0/keys",
            cache_jwk_set=True,
            lifespan=3600,
            timeout=10,
        )
    finally:
        auth.jwks.cache_clear()


def test_authentication_uses_enabled_sql_assignment_not_token_role(monkeypatch):
    from contextlib import contextmanager

    object_id, user_id, tenant, site = (uuid4() for _ in range(4))
    monkeypatch.setattr(auth, "verify_token", lambda _: {"oid": str(object_id), "roles": ["PlatformAdmin"]})
    cursor = Mock()
    cursor.fetchone.return_value = (user_id, object_id, "Operator")
    monkeypatch.setattr(
        auth, "rows", lambda _: [{"TenantId": tenant, "SiteId": site}, {"TenantId": tenant, "SiteId": None}]
    )

    @contextmanager
    def transaction():
        yield cursor

    monkeypatch.setattr(auth, "transaction", transaction)
    actor = auth.authenticate("Bearer token")
    assert actor.role == "Operator" and actor.user_id == str(user_id)
    assert actor.memberships == ((str(tenant), str(site)), (str(tenant), None))
    assert "IsEnabled=1" in cursor.execute.call_args_list[0].args[0]
    cursor.fetchone.return_value = None
    with pytest.raises(ApiError) as caught:
        auth.authenticate("Bearer token")
    assert caught.value.code == "ACCESS_NOT_ASSIGNED"
