"""Админка «Вход и каталог» и подключения хаба: настройки с журналом, живые проверки, защита от потери доступа,
сертификаты УЦ, «Что настроить в Keycloak», локальные учётки, блокировки, фото, проверка сотрудника."""
from __future__ import annotations

import logging
import threading
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .. import checks, keycloak_setup, photos, settings_store
from ..audit import audit
from ..auth import directory, local, sessions
from ..auth.deps import enrich, require_admin, require_auditor
from ..auth.principal import Principal
from ..config import get_settings
from ..db import get_db, session_scope
from ..models import (DirectoryGroup, DirectoryMembership, DirectoryUser, LocalAdmin, LocalUser, PolicyChange,
                      SyncRun)
from ..redis_client import get_redis
from ..settings_store import PolicyError
from ..tls import PemError, parse_pem

log = logging.getLogger(__name__)
router = APIRouter(prefix="/api/admin", tags=["admin-settings"])

IDENTITY_SECTIONS = {"oidc", "ldap", "roles", "ca", "local", "photos"}


def _dt(v):
    return v.isoformat() if v else None


def _ip(request: Request) -> str:
    return request.client.host if request.client else ""


# ------------------------------------------------------------------ чтение
@router.get("/settings")
def get_all(request: Request, p: Principal = Depends(require_auditor), db: Session = Depends(get_db)):
    s = get_settings()
    origin = request.headers.get("origin") or s.public_url
    return {
        **settings_store.describe(db),
        "redirect_uri": f"{origin.rstrip('/')}/auth/callback",
        "secrets_ready": settings_store.secrets_ready(),
        "four_eyes": s.four_eyes,
        "pending": db.scalar(select(func.count()).select_from(PolicyChange).where(PolicyChange.status == "pending")),
        "me": {"username": p.username, "auth_method": p.auth_method, "local": p.local},
    }


# ------------------------------------------------------------------ защита от потери доступа
def _section_touched(upd: dict, section: str) -> bool:
    return any(settings_store.EDITABLE[k].section == section for k in upd) or "corp_ca_pem" in upd


def warnings_for(p: Principal, db: Session, cur, cand, upd: dict) -> list[str]:
    """Предупреждения (409): сохранить можно только «всё равно»."""
    out = []
    if cand.oidc_enabled and (_section_touched(upd, "oidc") or "oidc_enabled" in upd):
        with settings_store.use_settings(cand):
            res = checks.run("oidc")
        if not res["ok"]:
            bad = next(x for x in res["steps"] if not x["ok"])
            out.append(f"Проверка Keycloak не прошла: {bad['step']} — {bad['detail']}")
    if cand.ldap_enabled and (_section_touched(upd, "ldap") or "ldap_enabled" in upd):
        with settings_store.use_settings(cand):
            res = checks.run("ldap")
        if not res["ok"]:
            bad = next(x for x in res["steps"] if not x["ok"])
            out.append(f"Проверка AD не прошла: {bad['step']} — {bad['detail']}")
    m = p.auth_method
    if (m == "oidc" and not cand.oidc_enabled) or (m == "local" and not cand.local_auth_enabled) or \
            (m == "ldap" and not (cand.ldap_enabled and cand.password_login_enabled)):
        out.append("Вы выключаете способ входа, которым вошли сами")
    named = db.scalar(select(func.count()).select_from(LocalAdmin)) or 0
    if not p.local and not p.named_admin:
        lower = {g.lower() for g in p.groups}
        if "admin_group" in upd and cand.admin_group.lower() not in lower:
            out.append(f"Вы не входите в новую группу администраторов {cand.admin_group} и потеряете права")
        if cur.admin_ad_group_enabled and not cand.admin_ad_group_enabled:
            out.append("Вас нет среди именных администраторов: после сохранения вы потеряете права")
    if cur.admin_ad_group_enabled and not cand.admin_ad_group_enabled and named == 0:
        out.append("«Только именные администраторы», а именных нет (останутся только локальные учётки)")
    if cand.admin_require_mfa and not cur.admin_require_mfa and not cand.oidc_enabled:
        out.append("Требование MFA включается, а выполнить его нечем: вход через Keycloak выключен")
    return out


class SaveIn(BaseModel):
    values: dict[str, Any] = Field(default_factory=dict)
    reason: str = ""
    force: bool = False


@router.put("/settings")
def put_all(body: SaveIn, request: Request, p: Principal = Depends(require_admin), db: Session = Depends(get_db)):
    if len(body.reason.strip()) < 5:
        raise HTTPException(400, "Укажите причину изменения (не короче 5 символов)")
    cur = settings_store.current()
    try:
        cand, upd = settings_store.candidate(body.values, base=cur)
    except PolicyError as e:
        raise HTTPException(400, str(e)) from e
    if not upd:
        return {"changed": [], **settings_store.describe(db)}
    errs = settings_store.hard_errors(cand)
    if errs:
        raise HTTPException(400, "; ".join(errs))
    warns = warnings_for(p, db, cur, cand, upd)
    if warns and not body.force:
        return JSONResponse({"detail": "Есть предупреждения", "warnings": warns}, status_code=409)
    weak = settings_store.weakening_keys(cur, upd)
    try:
        if cur.four_eyes and weak:
            ch = settings_store.record(db, cur, upd, p.username, body.reason.strip(), status="pending",
                                       weakening=True, forced=bool(warns))
            audit(db, p.username, "policy.change", ip=_ip(request), change=ch.id, status="pending", keys=sorted(upd))
            return JSONResponse({"pending": ch.id, "weakening": weak,
                                 "detail": "Ослабление защиты: изменение применит другой администратор"}, status_code=202)
        ch = settings_store.record(db, cur, upd, p.username, body.reason.strip(), status="applied",
                                   weakening=bool(weak), forced=bool(warns))
    except PolicyError as e:
        raise HTTPException(400, str(e)) from e
    audit(db, p.username, "policy.change", ip=_ip(request), change=ch.id, keys=sorted(upd), diff=ch.diff)
    if warns:
        audit(db, p.username, "identity.forced", ip=_ip(request), change=ch.id, warnings=warns)
    if cur.local_auth_enabled and not cand.local_auth_enabled:  # выключение локальных учёток — их сессии сразу
        for u in db.scalars(select(LocalUser)):
            sessions.destroy_all_for(f"local:{u.username}")
    return {"changed": sorted(upd), "change_id": ch.id, **settings_store.describe(db)}


class ResetIn(BaseModel):
    keys: list[str] = Field(default_factory=list)
    reason: str = ""


@router.post("/settings/reset")
def reset(body: ResetIn, request: Request, p: Principal = Depends(require_admin), db: Session = Depends(get_db)):
    if len(body.reason.strip()) < 5:
        raise HTTPException(400, "Укажите причину (не короче 5 символов)")
    from ..config import base_settings

    target = settings_store.current().model_copy(
        update={k: getattr(base_settings(), k) for k in (body.keys or settings_store.EDITABLE)})
    errs = settings_store.hard_errors(target)
    if errs:
        raise HTTPException(400, "После сброса: " + "; ".join(errs))
    n = settings_store.reset(db, body.keys or None, p.username, body.reason.strip())
    audit(db, p.username, "identity.reset" if set(body.keys or []) & {k for k, f in settings_store.EDITABLE.items()
                                                                       if f.section in IDENTITY_SECTIONS}
          else "policy.change", ip=_ip(request), keys=body.keys or "all", reset=n)
    return {"reset": n, **settings_store.describe(db)}


# ------------------------------------------------------------------ живые проверки
class TestIn(BaseModel):
    values: dict[str, Any] = Field(default_factory=dict)
    login: str = Field(default="", max_length=256)
    password: str = Field(default="", max_length=1024)
    picture: str = Field(default="", max_length=2_000_000)


@router.post("/settings/test/{kind}")
def test(kind: str, body: TestIn, request: Request, p: Principal = Depends(require_admin),
         db: Session = Depends(get_db)):
    """Те же функции, что вход, с несохранёнными значениями только в этом запросе. Ничего не сохраняет."""
    if kind not in {*checks.TESTS, "photos"}:
        raise HTTPException(404)
    try:
        cand, _ = settings_store.candidate(body.values)
    except PolicyError as e:
        raise HTTPException(400, str(e)) from e
    kw: dict[str, Any] = {}
    if kind == "ldap" and body.login:
        kw = {"login": body.login, "password": body.password}
    if kind == "photos":
        kw = {"login": body.login, "value": body.picture}
    with settings_store.use_settings(cand):
        res = checks.run(kind, **kw)
    audit(db, p.username, "identity.test", ip=_ip(request), kind=kind, ok=res["ok"])
    return res


# ------------------------------------------------------------------ журнал изменений, «четыре глаза», откат
@router.get("/settings/changes")
def changes(limit: int = 100, _: Principal = Depends(require_auditor), db: Session = Depends(get_db)):
    rows = db.scalars(select(PolicyChange).order_by(PolicyChange.id.desc()).limit(min(limit, 500)))
    return {"items": [{"id": c.id, "at": _dt(c.created_at), "actor": c.actor, "reason": c.reason, "keys": c.keys,
                       "diff": c.diff, "status": c.status, "weakening": c.weakening, "forced": c.forced,
                       "decided_by": c.decided_by, "decided_at": _dt(c.decided_at)} for c in rows]}


class DecisionIn(BaseModel):
    reason: str = ""


@router.post("/settings/changes/{change_id}/{action}")
def decide(change_id: int, action: str, body: DecisionIn, request: Request, p: Principal = Depends(require_admin),
           db: Session = Depends(get_db)):
    try:
        if action == "approve":
            ch = settings_store.approve(db, change_id, p.username)
            audit(db, p.username, "policy.approved", ip=_ip(request), change=change_id, author=ch.actor)
        elif action == "reject":
            settings_store.reject(db, change_id, p.username)
            audit(db, p.username, "policy.rejected", ip=_ip(request), change=change_id)
        elif action == "rollback":
            if len(body.reason.strip()) < 5:
                raise HTTPException(400, "Укажите причину отката (не короче 5 символов)")
            entry = settings_store.apply_rollback(db, change_id, p.username, body.reason.strip())
            audit(db, p.username, "policy.rollback", ip=_ip(request), change=change_id, entry=entry.id)
        else:
            raise HTTPException(404)
    except PermissionError as e:
        raise HTTPException(403, str(e)) from e
    except PolicyError as e:
        raise HTTPException(400, str(e)) from e
    return {"ok": True, **settings_store.describe(db)}


# ------------------------------------------------------------------ сертификаты УЦ, Keycloak
class PemIn(BaseModel):
    pem: str = Field(default="", max_length=400_000)


@router.post("/identity/ca/parse")
def ca_parse(body: PemIn, _: Principal = Depends(require_admin)):
    try:
        return {"certs": parse_pem(body.pem)}
    except PemError as e:
        raise HTTPException(400, str(e)) from e


class SetupIn(BaseModel):
    values: dict[str, Any] = Field(default_factory=dict)
    origin: str = Field(default="", max_length=512)


@router.post("/identity/keycloak-setup")
def keycloak_help(body: SetupIn, request: Request, _: Principal = Depends(require_admin)):
    try:
        cand, _ = settings_store.candidate(body.values)
    except PolicyError as e:
        raise HTTPException(400, str(e)) from e
    origin = body.origin or request.headers.get("origin") or ""
    if origin and not origin.startswith(("https://", "http://")):
        origin = ""
    return {"items": keycloak_setup.items(cand, origin), "text": keycloak_setup.instruction_text(cand, origin),
            "client": keycloak_setup.client_json(cand, origin)}


# ------------------------------------------------------------------ обзор
def _dc_status(url: str) -> dict:
    from ldap3 import Connection

    try:
        c = Connection(directory.server(url), receive_timeout=4)
        c.open()
        if get_settings().ldap_start_tls and not url.lower().startswith("ldaps://"):
            c.start_tls()
        c.unbind()
        return {"url": url, "ok": True, "detail": "TLS установлен"}
    except Exception as e:  # noqa: BLE001
        from ..tls import humanize

        return {"url": url, "ok": False, "detail": humanize(e.__cause__ or e)}


@router.get("/identity/overview")
def overview(_: Principal = Depends(require_auditor), db: Session = Depends(get_db)):
    import httpx

    from ..tls import context, humanize

    s = get_settings()
    kc = None
    if s.oidc_enabled:
        base = (s.oidc_internal_issuer or s.oidc_issuer).rstrip("/")
        try:
            r = httpx.get(f"{base}/.well-known/openid-configuration", timeout=4, verify=context(s.oidc_ca_file))
            ok = r.status_code == 200 and r.json().get("issuer") == s.oidc_issuer
            kc = {"ok": ok, "detail": base if ok else f"HTTP {r.status_code} или issuer не совпадает"}
        except Exception as e:  # noqa: BLE001
            kc = {"ok": False, "detail": humanize(e)}
    dcs = [_dc_status(u) for u in s.ldap_servers] if s.ldap_enabled else []
    last = db.scalar(select(SyncRun).where(SyncRun.kind == "ad").order_by(SyncRun.started_at.desc()).limit(1))
    try:
        certs = parse_pem(s.corp_ca_pem)
    except PemError as e:
        certs = [{"error": str(e)}]
    locks = sum(1 for _ in get_redis().scan_iter("fail:u:*"))
    return {
        "methods": {"local": s.local_auth_enabled, "oidc": s.oidc_enabled,
                    "ldap": s.ldap_enabled and s.password_login_enabled},
        "keycloak": kc, "controllers": dcs,
        "last_sync": {"at": _dt(last.started_at), "ok": last.ok, "stats": last.stats, "error": last.error}
        if last else None,
        "counts": {"users": db.scalar(select(func.count()).select_from(DirectoryUser)),
                   "groups": db.scalar(select(func.count()).select_from(DirectoryGroup)),
                   "memberships": db.scalar(select(func.count()).select_from(DirectoryMembership)),
                   "local_users": db.scalar(select(func.count()).select_from(LocalUser)),
                   "named_admins": db.scalar(select(func.count()).select_from(LocalAdmin))},
        "certs": certs, "photos": photos.summary(db), "lockouts": locks,
        "pending": db.scalar(select(func.count()).select_from(PolicyChange).where(PolicyChange.status == "pending")),
    }


# ------------------------------------------------------------------ проверка сотрудника
@router.get("/identity/check-user")
def check_user(login: str, _: Principal = Depends(require_admin), db: Session = Depends(get_db)):
    s = get_settings()
    login = login.strip()
    norm = directory.normalize_login(login).lower()
    rec = db.scalars(select(DirectoryUser).where(
        (func.lower(DirectoryUser.sam) == norm) | (func.lower(DirectoryUser.upn) == login.lower()))).all()
    out: dict[str, Any] = {"login": login, "mirror": None, "live": None, "local": None}
    lu = db.get(LocalUser, norm)
    if lu is not None:
        out["local"] = {"username": lu.username, "enabled": lu.enabled, "has_password": bool(lu.password_hash),
                        "must_change": lu.must_change}
    if len(rec) > 1:
        out["mirror"] = {"error": "найдено несколько учёток — сопоставление невозможно"}
    elif rec:
        u = rec[0]
        out["mirror"] = {"guid": u.guid, "sam": u.sam, "display_name": u.display_name, "enabled": u.enabled,
                         "synced_at": _dt(u.synced_at)}
    if s.ldap_enabled:
        try:
            conn = directory.service_connection()
            try:
                du = directory.find_user(conn, login)
                if du is None:
                    out["live"] = {"found": False}
                else:
                    out["live"] = {"found": True, "enabled": du.enabled, "dn": du.dn, "guid": du.guid,
                                   "groups": directory.groups_of(conn, du.dn)}
            finally:
                conn.unbind()
        except Exception as e:  # noqa: BLE001
            from ..tls import humanize

            out["live"] = {"error": humanize(e.__cause__ or e)}
    groups = (out["live"] or {}).get("groups") or (directory.user_groups(db, rec[0].guid) if len(rec) == 1 else [])
    sub = (out["live"] or {}).get("guid") or (rec[0].guid if len(rec) == 1 else f"local:{norm}")
    target = enrich(db, Principal(sub=sub, username=norm, ad_linked=bool(rec), groups=groups, mfa=False,
                                  local=lu is not None and lu.enabled))
    with_mfa = enrich(db, Principal(sub=sub, username=norm, ad_linked=bool(rec), groups=groups, mfa=True))
    out["roles"] = target.to_public()["roles"]
    out["admin"] = {"by_group": s.admin_ad_group_enabled and s.admin_group.lower() in {g.lower() for g in groups},
                    "named": target.named_admin, "local": target.local,
                    "without_mfa": target.is_admin, "with_mfa": with_mfa.is_admin or target.is_admin}
    out["sessions"] = len(sessions.list_for(sub)) + (len(sessions.list_for(f"local:{norm}")) if lu else 0)
    out["sub"] = sub
    return out


class RevokeIn(BaseModel):
    sub: str


@router.post("/identity/sessions/revoke")
def revoke_sessions(body: RevokeIn, request: Request, p: Principal = Depends(require_admin),
                    db: Session = Depends(get_db)):
    n = sessions.destroy_all_for(body.sub)
    if body.sub.startswith("local:") is False:
        u = db.get(DirectoryUser, body.sub)
        if u is not None:
            n += sessions.destroy_all_for(f"local:{u.sam.lower()}")
    audit(db, p.username, "auth.sessions_revoked", body.sub, ip=_ip(request), count=n)
    return {"terminated": n}


# ------------------------------------------------------------------ блокировки перебора
@router.get("/identity/lockouts")
def lockouts(_: Principal = Depends(require_admin)):
    r = get_redis()
    limit = get_settings().login_max_failures
    items = []
    for k in r.scan_iter("fail:u:*"):
        n = int(r.get(k) or 0)
        items.append({"login": k[len("fail:u:"):], "failures": n, "locked": n >= limit, "ttl": r.ttl(k)})
    return {"items": sorted(items, key=lambda x: -x["failures"])}


@router.delete("/identity/lockouts/{login}")
def unlock(login: str, request: Request, p: Principal = Depends(require_admin), db: Session = Depends(get_db)):
    get_redis().delete(f"fail:u:{login}")
    audit(db, p.username, "auth.unlock", login, ip=_ip(request))
    return {"ok": True}


# ------------------------------------------------------------------ фото
@router.post("/identity/photos/sync")
def photos_sync(request: Request, p: Principal = Depends(require_admin), db: Session = Depends(get_db)):
    s = get_settings()

    def run():
        with settings_store.use_settings(s), session_scope() as sdb:
            try:
                log.info("photos sync: %s", photos.sync_from_ad(sdb))
            except Exception as e:  # noqa: BLE001
                photos._note_error(f"синк AD: {e}")

    threading.Thread(target=run, name="photos-sync", daemon=True).start()
    audit(db, p.username, "photos.sync", ip=_ip(request))
    return {"started": True}


@router.get("/identity/photos")
def photos_summary(_: Principal = Depends(require_auditor), db: Session = Depends(get_db)):
    return photos.summary(db)


# ------------------------------------------------------------------ локальные учётки
def _user(u: LocalUser) -> dict:
    return {"username": u.username, "display_name": u.display_name, "enabled": u.enabled,
            "has_password": bool(u.password_hash), "must_change": u.must_change, "created_by": u.created_by,
            "created_at": _dt(u.created_at), "last_login": _dt(u.last_login)}


@router.get("/local-users")
def list_users(_: Principal = Depends(require_admin), db: Session = Depends(get_db)):
    return {"items": [_user(u) for u in db.scalars(select(LocalUser).order_by(LocalUser.username))],
            "min_length": local.min_length()}


class LocalUserIn(BaseModel):
    username: str = Field(pattern=r"^[a-zA-Z0-9._-]{2,64}$")
    display_name: str = Field(default="", max_length=256)


@router.post("/local-users")
def create_user(body: LocalUserIn, request: Request, p: Principal = Depends(require_admin),
                db: Session = Depends(get_db)):
    name = body.username.lower()
    if db.get(LocalUser, name):
        raise HTTPException(409, "Такая учётка уже есть")
    password = local.generate_password()
    db.add(LocalUser(username=name, password_hash=local.hash_password(password), display_name=body.display_name,
                     must_change=True, created_by=p.username, stamp=local.new_stamp()))
    db.commit()
    audit(db, p.username, "local_user.create", name, ip=_ip(request))
    return {"username": name, "temporary_password": password}


class LocalUserPatch(BaseModel):
    enabled: bool | None = None
    display_name: str | None = Field(default=None, max_length=256)
    password_action: str = ""  # generate | set | delete
    password: str = Field(default="", max_length=256)
    must_change: bool = True


def _other_admin_path(db: Session, keep: str) -> bool:
    s = get_settings()
    others = db.query(LocalUser).filter(LocalUser.enabled.is_(True), LocalUser.password_hash.isnot(None),
                                        LocalUser.username != keep).count()
    return others > 0 or s.oidc_enabled or (s.ldap_enabled and s.password_login_enabled)


@router.patch("/local-users/{username}")
def update_user(username: str, body: LocalUserPatch, request: Request, p: Principal = Depends(require_admin),
                db: Session = Depends(get_db)):
    u = db.get(LocalUser, username)
    if u is None:
        raise HTTPException(404)
    self_ = p.local and p.username == u.username
    losing = body.enabled is False or body.password_action == "delete"
    if losing and self_:
        raise HTTPException(400, "Нельзя отключить свою учётку или удалить свой пароль")
    if losing and not _other_admin_path(db, u.username):
        raise HTTPException(400, "Это последний способ входа: сначала настройте Keycloak или AD")
    out: dict[str, Any] = {}
    if body.display_name is not None:
        u.display_name = body.display_name
    if body.enabled is not None:
        u.enabled = body.enabled
        u.stamp = local.new_stamp()
    db.commit()
    if body.password_action == "generate":
        out["temporary_password"] = local.generate_password()
        local.set_password(db, u, out["temporary_password"], must_change=True)
    elif body.password_action == "set":
        problem = local.check_policy(body.password, u.username)
        if problem:
            raise HTTPException(400, problem)
        local.set_password(db, u, body.password, must_change=body.must_change)
    elif body.password_action == "delete":
        local.set_password(db, u, None, must_change=False)
    if body.enabled is False:
        sessions.destroy_all_for(f"local:{u.username}")
    audit(db, p.username, "local_user.update", u.username, ip=_ip(request), enabled=body.enabled,
          password=body.password_action or None)
    return {**_user(u), **out}


@router.delete("/local-users/{username}")
def delete_user(username: str, request: Request, p: Principal = Depends(require_admin),
                db: Session = Depends(get_db)):
    u = db.get(LocalUser, username)
    if u is None:
        raise HTTPException(404)
    if p.local and p.username == u.username:
        raise HTTPException(400, "Нельзя удалить свою учётку")
    if not _other_admin_path(db, u.username):
        raise HTTPException(400, "Это последний способ входа: сначала настройте Keycloak или AD")
    db.delete(u)
    db.commit()
    sessions.destroy_all_for(f"local:{username}")
    audit(db, p.username, "local_user.delete", username, ip=_ip(request))
    return {"ok": True}
