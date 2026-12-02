"""Зависимости FastAPI: кто выполняет запрос и что ему можно."""
from __future__ import annotations

import logging
import time

from fastapi import Depends, HTTPException, Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..config import get_settings
from ..db import get_db
from ..models import AccessGrant, DirectoryUser, LocalAdmin, LocalUser
from . import directory, oidc, sessions, tokens
from .principal import Principal

log = logging.getLogger(__name__)
RECHECK_SECONDS = 15 * 60


def enrich(db: Session, p: Principal) -> Principal:
    """Роли и выдачи доступа: на каждом запросе, чтобы изменения действовали без повторного входа."""
    s = get_settings()
    lower = {g.lower() for g in p.groups}
    p.named_admin = db.get(LocalAdmin, p.sub) is not None
    by_group = s.admin_ad_group_enabled and s.admin_group.lower() in lower
    p.in_admin_group = by_group or p.named_admin
    p.in_auditor_group = s.auditor_group.lower() in lower
    p.admin_require_mfa = s.admin_require_mfa
    grants = db.scalars(select(AccessGrant).where(AccessGrant.principal.in_(sorted(p.principals)))).all()
    p.grant_scopes = [list(g.scope_paths or []) for g in grants]
    p.toolkit = any(g.toolkit for g in grants)
    return p


def principal_from_session(db: Session, sid: str, data: dict) -> Principal | None:
    now = int(time.time())
    if data["auth_method"] == "oidc" and data.get("expires_at", 0) - 30 < now:
        try:
            tok = oidc.refresh(data["refresh_token"])
            data.update(access_token=tok["access_token"], expires_at=tok["expires_at"],
                        refresh_token=tok.get("refresh_token", data["refresh_token"]),
                        id_token=tok.get("id_token", data.get("id_token")))
            sessions.save(sid, data)
        except Exception as e:  # noqa: BLE001  отказ Keycloak = конец сессии
            log.info("refresh failed, ending session: %s", e)
            sessions.destroy(sid)
            return None
    if data["auth_method"] == "ldap" and now - data.get("rechecked", 0) > RECHECK_SECONDS:
        state = directory.recheck_user(data["sub"])
        if state is False:
            sessions.destroy(sid)
            return None
        if state is True:
            data["rechecked"] = now
            sessions.save(sid, data)

    if data["auth_method"] == "local":
        user = db.get(LocalUser, data["username"])
        # выключенные локальные учётки, отключённая учётка или новая «печать» (смена пароля) — конец сессии
        if (not get_settings().local_auth_enabled or user is None or not user.enabled or not user.password_hash
                or user.must_change or data.get("stamp", "") != (user.stamp or "")):
            sessions.destroy(sid)
            return None
        guid = data.get("ad_guid") or ""
        rec = db.get(DirectoryUser, guid) if guid else None
        p = Principal(sub=rec.guid if rec else data["sub"], username=user.username,
                      display_name=user.display_name or (rec.display_name if rec else ""),
                      email=rec.mail if rec else "", auth_method="local", local=True, session_sub=data["sub"],
                      groups=directory.user_groups(db, rec.guid) if rec else [])
        return enrich(db, p)

    s = get_settings()
    p = Principal(sub=data["sub"], username=data["username"], display_name=data.get("display_name", ""),
                  email=data.get("email", ""), auth_method=data["auth_method"], mfa=data.get("mfa", False),
                  ad_linked=data.get("ad_linked", False), session_sub=data["sub"])
    if p.ad_linked:
        rec = db.get(DirectoryUser, p.sub)
        if rec is not None and not rec.enabled:
            sessions.destroy(sid)
            return None
    mirror = directory.user_groups(db, p.sub) if p.ad_linked else []
    token = [g for g in data.get("token_groups", []) if not g.lower().startswith("local:")]
    if data["auth_method"] != "oidc" or s.group_source == "ldap":
        p.groups = mirror
    elif s.group_source == "token":
        p.groups = token
    else:
        p.groups = sorted(set(mirror) | set(token))
    return enrich(db, p)


def principal_from_token(db: Session, raw: str) -> Principal | None:
    rec = tokens.resolve(db, raw, "personal")
    if rec is None:
        return None
    user = db.get(DirectoryUser, rec.owner_sub)
    if user is None or not user.enabled:
        return None
    p = Principal(sub=user.guid, username=user.sam, display_name=user.display_name, email=user.mail,
                  auth_method="token", ad_linked=True, via_token=True,
                  groups=directory.user_groups(db, user.guid))
    return enrich(db, p)


def optional_principal(request: Request, db: Session = Depends(get_db)) -> Principal | None:
    auth = request.headers.get("authorization", "")
    if auth.lower().startswith("bearer "):
        return principal_from_token(db, auth[7:].strip())
    sid = request.cookies.get(get_settings().cookie_name, "")
    data = sessions.load(sid)
    if not data:
        return None
    request.state.sid = sid
    return principal_from_session(db, sid, data)


def current_principal(p: Principal | None = Depends(optional_principal)) -> Principal:
    if p is None:
        raise HTTPException(401, "not authenticated")
    return p


def require_access(p: Principal = Depends(current_principal)) -> Principal:
    if not p.has_access:
        raise HTTPException(403, "access to the hub is not granted")
    return p


def require_admin(p: Principal = Depends(current_principal)) -> Principal:
    if not p.is_admin:
        raise HTTPException(403, "administrator role required")
    return p


def require_auditor(p: Principal = Depends(current_principal)) -> Principal:
    if not p.is_auditor:
        raise HTTPException(403, "auditor role required")
    return p


def require_toolkit(p: Principal = Depends(current_principal)) -> Principal:
    if not p.can_use_toolkit:
        raise HTTPException(403, "toolkit access is not granted")
    return p
