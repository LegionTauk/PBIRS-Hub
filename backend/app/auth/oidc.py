"""Keycloak (OIDC): discovery, Authorization Code + PKCE, проверка JWT по JWKS, обновление токенов."""
from __future__ import annotations

import base64
import hashlib
import secrets
import time
from urllib.parse import urlencode

import httpx
import jwt

from ..config import get_settings
from ..redis_client import get_json, set_json

ALLOWED_ALGS = ["RS256", "RS384", "RS512", "ES256", "ES384", "PS256"]
LEEWAY = 30


class OidcError(Exception):
    pass


def _verify():
    from ..tls import context

    return context(get_settings().oidc_ca_file)


def _internal(url: str) -> str:
    """Подменить внешний адрес Keycloak на внутренний для серверных запросов."""
    s = get_settings()
    if s.oidc_internal_issuer and url.startswith(s.oidc_issuer):
        return s.oidc_internal_issuer + url[len(s.oidc_issuer):]
    return url


def metadata(force: bool = False) -> dict:
    cached = None if force else get_json("oidc:meta")
    if cached:
        return cached
    s = get_settings()
    base = s.oidc_internal_issuer or s.oidc_issuer
    r = httpx.get(f"{base}/.well-known/openid-configuration", timeout=5, verify=_verify())
    r.raise_for_status()
    meta = r.json()
    if meta.get("issuer") != s.oidc_issuer:
        raise OidcError(f"issuer mismatch: {meta.get('issuer')} != {s.oidc_issuer}")
    set_json("oidc:meta", meta, ttl=3600)
    return meta


def _jwks(force: bool = False) -> dict:
    cached = None if force else get_json("oidc:jwks")
    if cached:
        return cached
    r = httpx.get(_internal(metadata()["jwks_uri"]), timeout=5, verify=_verify())
    r.raise_for_status()
    keys = r.json()
    set_json("oidc:jwks", keys, ttl=3600)
    return keys


def _key_for(token: str):
    kid = jwt.get_unverified_header(token).get("kid")
    for attempt in (False, True):  # при ротации ключей перечитываем JWKS один раз
        for k in _jwks(force=attempt).get("keys", []):
            if k.get("kid") == kid and k.get("use", "sig") == "sig":
                return jwt.PyJWK(k).key
    raise OidcError("signing key not found")


def verify_token(token: str, audience: str | None = None, nonce: str | None = None) -> dict:
    s = get_settings()
    try:
        claims = jwt.decode(
            token,
            _key_for(token),
            algorithms=ALLOWED_ALGS,
            audience=audience or s.oidc_audience or s.oidc_client_id,
            issuer=s.oidc_issuer,
            leeway=LEEWAY,
            options={"require": ["exp", "iat", "iss", "sub"]},
        )
    except jwt.PyJWTError as e:
        raise OidcError(f"invalid token: {e}") from e
    if nonce is not None and claims.get("nonce") != nonce:
        raise OidcError("nonce mismatch")
    return claims


def pkce_pair() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(64)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    return verifier, challenge


def authorize_url(state: str, nonce: str, challenge: str, step_up_mfa: bool = False) -> str:
    s = get_settings()
    params = {
        "client_id": s.oidc_client_id,
        "response_type": "code",
        "scope": s.oidc_scopes or "openid",
        "redirect_uri": f"{s.public_url}/auth/callback",
        "state": state,
        "nonce": nonce,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
    }
    if step_up_mfa and s.mfa_acr_values:
        params["acr_values"] = " ".join(s.mfa_acr_values)
    return f"{metadata()['authorization_endpoint']}?{urlencode(params)}"


def _token_request(data: dict) -> dict:
    s = get_settings()
    r = httpx.post(
        _internal(metadata()["token_endpoint"]),
        data=data,
        auth=(s.oidc_client_id, s.oidc_client_secret),
        timeout=10,
        verify=_verify(),
    )
    if r.status_code != 200:
        raise OidcError(f"token endpoint {r.status_code}: {r.text[:300]}")
    tok = r.json()
    tok["expires_at"] = int(time.time()) + int(tok.get("expires_in", 300))
    return tok


def exchange_code(code: str, verifier: str) -> dict:
    s = get_settings()
    return _token_request({
        "grant_type": "authorization_code",
        "code": code,
        "redirect_uri": f"{s.public_url}/auth/callback",
        "code_verifier": verifier,
    })


def refresh(refresh_token: str) -> dict:
    return _token_request({"grant_type": "refresh_token", "refresh_token": refresh_token})


def has_mfa(claims: dict) -> bool:
    s = get_settings()
    if str(claims.get("acr", "")) in s.mfa_acr_values:
        return True
    return bool(set(claims.get("amr", []) or []) & set(s.mfa_amr_values))


def logout_url(id_token: str | None) -> str | None:
    try:
        end = metadata().get("end_session_endpoint")
    except Exception:  # noqa: BLE001
        return None
    if not end:
        return None
    s = get_settings()
    q = {"post_logout_redirect_uri": s.public_url.rstrip("/") + "/auth/signout-callback", "client_id": s.oidc_client_id}
    if id_token:
        q["id_token_hint"] = id_token
    return f"{end}?{urlencode(q)}"


def userinfo(access_token: str) -> dict:
    ep = metadata().get("userinfo_endpoint")
    if not ep:
        return {}
    r = httpx.get(_internal(ep), headers={"Authorization": f"Bearer {access_token}"}, timeout=10, verify=_verify())
    r.raise_for_status()
    return r.json()


def token_groups(claims: dict) -> list[str]:
    """Группы из claim токена: путь /A/B → B, только с префиксом платформы, без local:*."""
    s = get_settings()
    raw = claims.get(s.oidc_groups_claim) or []
    if isinstance(raw, str):
        raw = [raw]
    out = set()
    for g in raw:
        name = str(g).rstrip("/").rsplit("/", 1)[-1]
        if not name or name.lower().startswith("local:"):
            continue
        if s.ldap_group_prefix and not name.lower().startswith(s.ldap_group_prefix.lower()):
            continue
        out.add(name)
    return sorted(out)
