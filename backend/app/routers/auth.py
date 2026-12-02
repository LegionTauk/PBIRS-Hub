"""Вход: локальные учётки хаба, Keycloak (BFF + PKCE) и пароль домена в AD."""
from __future__ import annotations

import hashlib
import hmac
import logging
import secrets
import time

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import HTMLResponse, RedirectResponse
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from .. import photos
from ..audit import audit
from ..auth import directory, local, oidc, sessions
from ..auth.deps import current_principal, optional_principal
from ..auth.principal import Principal
from ..config import get_settings
from ..db import get_db
from ..models import DirectoryUser, LocalUser, UserPhoto
from ..redis_client import get_redis, pop_json, set_json

log = logging.getLogger(__name__)
router = APIRouter(prefix="/auth", tags=["auth"])

IP_FAIL_LIMIT = 20
CSRF_COOKIE = "hub_csrf"
CHANGE_TTL = 600


def safe_next(value: str | None) -> str:
    """Только относительный путь, иначе открытый редирект."""
    if not value or not value.startswith("/") or value.startswith("//") or "\\" in value:
        return "/"
    return value


def _client_ip(request: Request) -> str:
    return request.client.host if request.client else ""


def _check_transport(request: Request) -> None:
    """Secure-cookie по http браузер молча выбросит, и вход зациклится. Скажем об этом прямо."""
    if not get_settings().cookie_secure:
        return
    from urllib.parse import urlsplit

    origin = request.headers.get("origin", "")
    if origin:  # Origin браузера — фактическая схема страницы, независимо от прокси
        parts = urlsplit(origin)
        proto, host = parts.scheme, parts.hostname or ""
    else:
        proto = (request.headers.get("x-forwarded-proto") or request.url.scheme).split(",")[0].strip()
        host = (request.headers.get("host") or "").split(":")[0]
    if proto != "https" and host not in ("localhost", "127.0.0.1", "::1"):
        raise HTTPException(400, "Хаб открыт по http, а COOKIE_SECURE=true: браузер не сохранит сессию. "
                                 "Откройте хаб по https или поставьте COOKIE_SECURE=false в .env и перезапустите.")


def _set_cookie(resp: Response, sid: str) -> None:
    s = get_settings()
    resp.set_cookie(s.cookie_name, sid, httponly=True, secure=s.cookie_secure, samesite="lax", path="/",
                    max_age=s.session_absolute_hours * 3600)


def _login_error(code: str) -> RedirectResponse:
    return RedirectResponse(f"/login?local=1&error={code}", 303)


def _meta(request: Request) -> dict:
    return {"ip": _client_ip(request), "ua": request.headers.get("user-agent", "")[:200]}


# ------------------------------------------------------------------ защита от перебора
def _locked(login: str, ip: str) -> bool:
    r = get_redis()
    return (int(r.get(f"fail:u:{login}") or 0) >= get_settings().login_max_failures
            or int(r.get(f"fail:ip:{ip}") or 0) >= IP_FAIL_LIMIT)


def _fail(login: str, ip: str) -> None:
    r = get_redis()
    for k in (f"fail:u:{login}", f"fail:ip:{ip}"):
        r.incr(k)
        r.expire(k, get_settings().login_lock_seconds)


def _clear_fail(login: str) -> None:
    get_redis().delete(f"fail:u:{login}")


def _check_csrf(request: Request, value: str) -> None:
    cookie = request.cookies.get(CSRF_COOKIE, "")
    if not cookie or not hmac.compare_digest(cookie, value):
        raise HTTPException(403, "csrf")


# ------------------------------------------------------------------ Keycloak
@router.get("/login")
def login(next: str = "/", local: int = 0):
    s = get_settings()
    if s.oidc_enabled and s.oidc_auto_redirect and not local:
        try:
            oidc.metadata()  # Keycloak жив? Иначе страница входа с ошибкой, без петли редиректов
            return RedirectResponse(f"/auth/login/oidc?next={safe_next(next)}", 302)
        except Exception as e:  # noqa: BLE001
            log.warning("OIDC discovery failed: %s", e)
            return _login_error("idp_unavailable")
    return RedirectResponse(f"/login?next={safe_next(next)}" + ("&local=1" if local else ""), 302)


@router.get("/login/oidc")
def login_oidc(next: str = "/", mfa: int = 0):
    if not get_settings().oidc_enabled:
        raise HTTPException(404)
    state, nonce = secrets.token_urlsafe(24), secrets.token_urlsafe(24)
    verifier, challenge = oidc.pkce_pair()
    set_json(f"login:{state}", {"verifier": verifier, "nonce": nonce, "next": safe_next(next)}, ttl=600)
    try:
        return RedirectResponse(oidc.authorize_url(state, nonce, challenge, step_up_mfa=bool(mfa)), 302)
    except Exception:  # noqa: BLE001
        return _login_error("idp_unavailable")


@router.get("/callback")
def callback(request: Request, code: str = "", state: str = "", error: str = "", db: Session = Depends(get_db)):
    s = get_settings()
    if not s.oidc_enabled:  # выключенный Keycloak ответов не принимает
        return _login_error("idp_disabled")
    if error:
        return _login_error("idp_" + "".join(c for c in error if c.isalnum() or c == "_")[:40])
    saved = pop_json(f"login:{state}") if state else None  # одноразовый state
    if not saved or not code:
        return _login_error("state")
    try:
        tok = oidc.exchange_code(code, saved["verifier"])
        id_claims = oidc.verify_token(tok["id_token"], nonce=saved["nonce"])
        access = oidc.verify_token(tok["access_token"])
    except Exception as e:  # noqa: BLE001
        log.warning("OIDC callback failed: %s", e)
        audit(db, "", "auth.login_failed", method="oidc", reason=str(e)[:200], ip=_client_ip(request))
        return _login_error("token")

    claims = {**access, **id_claims}
    data = {
        "auth_method": "oidc",
        "sub": claims["sub"],
        "username": claims.get("preferred_username", claims["sub"]),
        "display_name": claims.get("name", ""),
        "email": claims.get("email", ""),
        "mfa": oidc.has_mfa(claims),
        "ad_linked": False,
        "token_groups": oidc.token_groups(claims),
        "access_token": tok["access_token"],
        "refresh_token": tok.get("refresh_token", ""),
        "id_token": tok["id_token"],
        "expires_at": tok["expires_at"],
        **_meta(request),
    }
    rec = directory.lookup(db, str(claims.get(s.ldap_match_claim, "")))
    if rec is None and s.ldap_require_match:
        audit(db, data["username"], "auth.login_failed", method="oidc", reason="not_linked", ip=_client_ip(request))
        return _login_error("not_linked")
    if rec is not None:
        if not rec.enabled:
            audit(db, rec.sam, "auth.login_failed", method="oidc", reason="disabled", ip=_client_ip(request))
            return _login_error("disabled")
        data.update(sub=rec.guid, username=rec.sam, ad_linked=True, dn=rec.dn,
                    display_name=data["display_name"] or rec.display_name)
    sid = sessions.create(data)
    in_admin = s.admin_ad_group_enabled and s.admin_group.lower() in {
        g.lower() for g in (directory.user_groups(db, data["sub"]) if data["ad_linked"] else []) + data["token_groups"]}
    if in_admin and s.admin_require_mfa and not data["mfa"]:
        audit(db, data["username"], "auth.admin_without_mfa", ip=_client_ip(request))
    audit(db, data["username"], "auth.login", method="oidc", mfa=data["mfa"], ip=_client_ip(request))
    photos.on_login(data["sub"], claims=id_claims, access_token=tok["access_token"], dn=data.get("dn"),
                    ad_linked=data["ad_linked"])
    resp = RedirectResponse(saved["next"], 303)
    _set_cookie(resp, sid)
    return resp


@router.get("/signout-callback")
def signout_callback():
    return RedirectResponse("/login?logged_out=1&local=1", 303)


# ------------------------------------------------------------------ CSRF для форм
@router.get("/csrf")
def csrf():
    token = secrets.token_urlsafe(24)
    resp = Response(content='{"csrf":"%s"}' % token, media_type="application/json")
    s = get_settings()
    resp.set_cookie(CSRF_COOKIE, token, httponly=True, secure=s.cookie_secure, samesite="strict", path="/auth")
    return resp


class PasswordLogin(BaseModel):
    username: str = Field(max_length=256)
    password: str = Field(max_length=1024)
    csrf: str
    method: str = ""  # local | ldap | "" (сначала локальная учётка, потом AD)


def _local_session(db: Session, user: LocalUser, request: Request) -> Response:
    rec = directory.lookup_sam(db, user.username)  # тот же логин в домене = тот же сотрудник
    sid = sessions.create({"auth_method": "local", "sub": f"local:{user.username}", "username": user.username,
                           "display_name": user.display_name, "email": "", "mfa": False, "ad_linked": False,
                           "stamp": user.stamp, "ad_guid": rec.guid if rec else "", **_meta(request)})
    resp = Response(content='{"ok":true}', media_type="application/json")
    _set_cookie(resp, sid)
    return resp


def _issue_change_token(username: str) -> str:
    token = secrets.token_urlsafe(32)
    set_json(f"pwchange:{hashlib.sha256(token.encode()).hexdigest()}", {"username": username}, ttl=CHANGE_TTL)
    return token


def _try_local(db: Session, body: PasswordLogin, request: Request) -> Response | None:
    s = get_settings()
    if not s.local_auth_enabled:
        return None
    user = local.authenticate(db, body.username, body.password)
    if user is None:
        return None
    login = f"local:{user.username}"
    _clear_fail(login)
    if user.must_change:  # до смены пароля сессия не выдаётся
        audit(db, login, "auth.password_change_required", ip=_client_ip(request))
        return Response(content='{"must_change_password":true,"change_token":"%s"}' % _issue_change_token(user.username),
                        media_type="application/json")
    audit(db, login, "auth.login", method="local", ip=_client_ip(request))
    return _local_session(db, user, request)


@router.post("/login/local")
def login_local(body: PasswordLogin, request: Request, db: Session = Depends(get_db)):
    _check_transport(request)
    _check_csrf(request, body.csrf)
    if not get_settings().local_auth_enabled:
        raise HTTPException(404, "Локальные учётные записи выключены")
    login, ip = "local:" + body.username.strip().lower(), _client_ip(request)
    if _locked(login, ip):
        audit(db, login, "auth.login_blocked", ip=ip)
        raise HTTPException(429, "Слишком много попыток, попробуйте позже")
    resp = _try_local(db, body, request)
    if resp is None:
        _fail(login, ip)
        audit(db, login, "auth.login_failed", method="local", ip=ip)
        raise HTTPException(401, "Неверное имя пользователя или пароль")
    return resp


@router.post("/login/password")
def login_password(body: PasswordLogin, request: Request, db: Session = Depends(get_db)):
    """Одна форма: логин с локальным паролем входит как локальный, остальные — через AD."""
    s = get_settings()
    _check_transport(request)
    _check_csrf(request, body.csrf)
    ldap_on = s.ldap_enabled and s.password_login_enabled
    if not (ldap_on or s.local_auth_enabled):
        raise HTTPException(404)
    ip = _client_ip(request)
    generic = HTTPException(401, "Неверное имя пользователя или пароль")
    if body.method != "ldap" and s.local_auth_enabled:
        llogin = "local:" + body.username.strip().lower()
        if not _locked(llogin, ip):
            resp = _try_local(db, body, request)
            if resp is not None:
                return resp
        if body.method == "local" or not ldap_on:
            _fail(llogin, ip)
            audit(db, llogin, "auth.login_failed", method="local", ip=ip)
            raise generic
    login = directory.normalize_login(body.username).lower()
    if _locked(login, ip):
        audit(db, login, "auth.login_blocked", ip=ip)
        raise HTTPException(429, "Слишком много попыток, попробуйте позже")
    try:
        user = directory.authenticate(body.username, body.password)
    except directory.AuthFailed:
        _fail(login, ip)
        audit(db, login, "auth.login_failed", method="ldap", ip=ip)
        raise generic from None
    except Exception as e:  # noqa: BLE001  недоступность AD — не неудача пароля
        log.error("AD unavailable: %s", e)
        raise HTTPException(503, "Контроллер домена недоступен, войдите другим способом") from e
    _clear_fail(login)
    directory.upsert_user(db, user, user.groups)  # сразу обновляем зеркало, не ждём синка
    db.commit()
    sid = sessions.create({
        "auth_method": "ldap", "sub": user.guid, "username": user.sam, "display_name": user.display_name,
        "email": user.mail, "mfa": False, "ad_linked": True, "dn": user.dn, "rechecked": int(time.time()),
        **_meta(request),
    })
    audit(db, user.sam, "auth.login", method="ldap", ip=ip)
    photos.on_login(user.guid, dn=user.dn, ad_linked=True)
    resp = Response(content='{"ok":true}', media_type="application/json")
    _set_cookie(resp, sid)
    return resp


# ------------------------------------------------------------------ смена пароля локальной учётки
class InitialPassword(BaseModel):
    change_token: str
    current_password: str = Field(max_length=1024)
    new_password: str = Field(max_length=1024)
    csrf: str


@router.post("/password/initial")
def initial_password(body: InitialPassword, request: Request, db: Session = Depends(get_db)):
    """Первый вход: смена временного пароля по одноразовому токену, только потом — сессия."""
    _check_transport(request)
    _check_csrf(request, body.csrf)
    data = get_redis().get(f"pwchange:{hashlib.sha256(body.change_token.encode()).hexdigest()}")
    if not data:
        raise HTTPException(400, "Время на смену пароля истекло, войдите ещё раз")
    import json

    username = json.loads(data)["username"]
    user = db.get(LocalUser, username)
    ip = _client_ip(request)
    if user is None or not user.enabled or not local.verify_password(body.current_password, user.password_hash):
        _fail(f"local:{username}", ip)
        raise HTTPException(400, "Временный пароль указан неверно")
    if body.new_password == body.current_password:
        raise HTTPException(400, "Новый пароль не может совпадать с временным")
    problem = local.check_policy(body.new_password, user.username)
    if problem:
        raise HTTPException(400, problem)
    local.set_password(db, user, body.new_password, must_change=False)
    pop_json(f"pwchange:{hashlib.sha256(body.change_token.encode()).hexdigest()}")
    audit(db, f"local:{username}", "auth.password_changed", ip=ip)
    audit(db, f"local:{username}", "auth.login", method="local", ip=ip)
    return _local_session(db, user, request)


class PasswordChange(BaseModel):
    current_password: str = Field(max_length=1024)
    new_password: str = Field(max_length=1024)
    csrf: str


@router.post("/password")
def change_password(body: PasswordChange, request: Request, db: Session = Depends(get_db),
                    p: Principal = Depends(current_principal)):
    if not p.local:
        raise HTTPException(400, "Пароль меняется в Active Directory / Keycloak")
    _check_csrf(request, body.csrf)
    user = db.get(LocalUser, p.username)
    login, ip = f"local:{p.username}", _client_ip(request)
    if _locked(login, ip):
        raise HTTPException(429, "Слишком много попыток, попробуйте позже")
    if user is None or not local.verify_password(body.current_password, user.password_hash):
        _fail(login, ip)
        raise HTTPException(400, "Текущий пароль указан неверно")
    if body.new_password == body.current_password:
        raise HTTPException(400, "Новый пароль должен отличаться от текущего")
    problem = local.check_policy(body.new_password, user.username)
    if problem:
        raise HTTPException(400, problem)
    local.set_password(db, user, body.new_password, must_change=False)  # завершает все прежние сессии
    audit(db, login, "auth.password_changed", ip=ip)
    return _local_session(db, user, request)


# ------------------------------------------------------------------ сессии, выход, профиль
@router.get("/sessions")
def my_sessions(request: Request, p: Principal = Depends(current_principal)):
    current = getattr(request.state, "sid", "")
    return {"items": sessions.list_for(p.session_sub or p.sub, current)}


@router.post("/sessions/terminate-others")
def terminate_others(request: Request, db: Session = Depends(get_db), p: Principal = Depends(current_principal)):
    n = sessions.destroy_others(p.session_sub or p.sub, getattr(request.state, "sid", ""))
    audit(db, p.username, "auth.sessions_terminated", count=n)
    return {"terminated": n}


@router.post("/logout")
def logout(request: Request, db: Session = Depends(get_db)):
    s = get_settings()
    sid = request.cookies.get(s.cookie_name, "")
    data = sessions.load(sid)
    redirect = "/login?logged_out=1"
    if data:
        sessions.destroy(sid)
        audit(db, data.get("username", ""), "auth.logout")
        if data.get("auth_method") == "oidc":
            redirect = oidc.logout_url(data.get("id_token")) or redirect
    resp = Response(content='{"redirect":"%s"}' % redirect.replace('"', ""), media_type="application/json")
    resp.delete_cookie(s.cookie_name, path="/")
    return resp


def login_methods() -> dict:
    s = get_settings()
    return {"local": s.local_auth_enabled, "oidc": s.oidc_enabled,
            "password": s.ldap_enabled and s.password_login_enabled,
            "oidc_label": s.oidc_button_label, "ldap_label": s.ldap_login_label, "domain": s.ldap_domain,
            **(_demo_hint() if s.demo_mode else {})}


def _demo_hint() -> dict:
    from ..demo import DEMO_LOGIN, DEMO_PASSWORD

    return {"demo": {"login": DEMO_LOGIN, "password": DEMO_PASSWORD}}


@router.get("/me")
def me(p: Principal | None = Depends(optional_principal), db: Session = Depends(get_db)):
    methods = login_methods()
    if p is None:
        return {"authenticated": False, "methods": methods}
    photo = db.get(UserPhoto, p.photo_sub) if get_settings().photos_enabled else None
    out = {"authenticated": True, "methods": methods, **p.to_public()}
    if photo is not None:
        out["photo"] = {"url": f"/api/photos/{p.photo_sub}?v={photo.sha256[:12]}", "source": photo.source,
                        "updated_at": photo.updated_at.isoformat()}
    if p.ad_linked:
        u = db.get(DirectoryUser, p.sub)
        out["ad"] = {"dn": u.dn, "upn": u.upn} if u else None
    return out


@router.get("/error", response_class=HTMLResponse)
def error_page(code: str = ""):
    """Ошибки возврата из Keycloak — понятной страницей (SPA показывает её на /login)."""
    return RedirectResponse(f"/login?local=1&error={''.join(c for c in code if c.isalnum() or c == '_')[:40]}", 303)
