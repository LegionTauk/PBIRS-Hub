from __future__ import annotations

import json
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response

from .db import create_all
from .routers import admin, agent, analytics, auth, monitoring, photos, settings, toolkit

log = logging.getLogger(__name__)


def _same_origin(origin: str, request: Request, public_url: str) -> bool:
    """Свой origin: внешний адрес из настроек или тот хост, на который пришёл запрос (до настройки public_url)."""
    from urllib.parse import urlsplit

    if origin.rstrip("/") == public_url.rstrip("/"):
        return True
    host = request.headers.get("x-forwarded-host") or request.headers.get("host") or ""
    return bool(host) and urlsplit(origin).netloc.lower() == host.split(",")[0].strip().lower()


def _bootstrap_local_admin() -> None:
    """Обычно первого администратора создаёт install.sh (manage bootstrap-admin) и печатает пароль один раз.
    BOOTSTRAP_ADMIN_PASSWORD — только для автоматизированных установок."""
    from .auth import local
    from .config import base_settings
    from .db import session_scope

    b = base_settings()
    if not b.bootstrap_admin_password:
        return
    try:
        with session_scope() as db:
            local.bootstrap(db, b.bootstrap_admin_login, b.bootstrap_admin_name, b.bootstrap_admin_password)
    except Exception as e:  # noqa: BLE001  гонка двух процессов при первом старте
        log.warning("bootstrap local admin: %s", e)


def _demo() -> None:
    from .config import base_settings

    if not base_settings().demo_mode:
        return
    from . import demo
    from .db import session_scope

    try:
        with session_scope() as db:
            demo.ensure_demo_user(db)
            demo.seed(db)
    except Exception as e:  # noqa: BLE001  гонка api и worker при первом старте
        log.warning("demo seed: %s", e)


def startup_problems() -> list[str]:
    """В prod приложение не стартует с опасными настройками."""
    from . import settings_store
    from .config import base_settings, get_settings

    b, s = base_settings(), get_settings()
    out = []
    if b.env != "prod":
        return out
    if len(b.hub_secret_key) < 32 or b.hub_secret_key.lower() in ("changeme", "change-me", "secret"):
        out.append("HUB_SECRET_KEY пуст, короче 32 символов или по умолчанию (install.sh генерирует его)")
    if not s.public_url:
        out.append("PUBLIC_URL пуст")
    out += settings_store.hard_errors(s)
    return out


def create_app() -> FastAPI:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        create_all()
        problems = startup_problems()
        if problems:
            for msg in problems:
                log.critical("Отказ старта: %s", msg)
            raise RuntimeError("Отказ старта (ENV=prod): " + "; ".join(problems))
        _bootstrap_local_admin()
        _demo()
        yield

    app = FastAPI(title="PBIRS Hub", docs_url="/api/docs", openapi_url="/api/openapi.json", redoc_url=None,
                  lifespan=lifespan)

    @app.middleware("http")
    async def request_id(request: Request, call_next):
        import re
        import uuid

        from .audit import request_id as rid_var

        rid = request.headers.get("x-request-id", "")
        if not re.fullmatch(r"[A-Za-z0-9._-]{8,64}", rid):
            rid = uuid.uuid4().hex
        token = rid_var.set(rid)
        try:
            resp = await call_next(request)
        except Exception:  # непойманная ошибка: JSON с номером запроса вместо текста «Internal Server Error»
            logging.getLogger("hub").exception("unhandled error %s %s request_id=%s", request.method,
                                               request.url.path, rid)
            resp = JSONResponse({"detail": "Внутренняя ошибка сервера. Номер запроса для администратора: " + rid,
                                 "request_id": rid}, status_code=500)
        finally:
            rid_var.reset(token)
        resp.headers["X-Request-ID"] = rid
        return resp

    @app.middleware("http")
    async def language(request: Request, call_next):
        """Язык ответа: русский или английский (перевод строк в JSON)."""
        from . import i18n

        lang = i18n.pick(request.cookies.get("hub_lang"), request.headers.get("x-hub-lang"),
                         request.headers.get("accept-language"))
        token = i18n.LANG.set(lang)
        try:
            resp = await call_next(request)
        finally:
            i18n.LANG.reset(token)
        if lang != "en" or not resp.headers.get("content-type", "").startswith("application/json") \
                or request.url.path.startswith(("/api/agent/", "/llm/")):
            return resp
        body = b"".join([chunk async for chunk in resp.body_iterator])
        try:
            data = i18n.walk(json.loads(body))
        except ValueError:
            data = None
        out = Response(body, status_code=resp.status_code) if data is None else JSONResponse(data, resp.status_code)
        keep = [(k, v) for k, v in resp.raw_headers if k.lower() not in (b"content-length", b"content-type")]
        out.raw_headers = keep + [(k, v) for k, v in out.raw_headers if k.lower() in (b"content-length", b"content-type")]
        return out

    @app.middleware("http")
    async def security_headers(request: Request, call_next):
        resp = await call_next(request)
        resp.headers.setdefault("X-Content-Type-Options", "nosniff")
        resp.headers.setdefault("Referrer-Policy", "same-origin")
        resp.headers.setdefault("Cache-Control", "no-store")
        return resp

    @app.middleware("http")
    async def csrf_origin(request: Request, call_next):
        """Изменяющие запросы с cookie-сессией — только со своего origin (Bearer-токены не затрагивает)."""
        from .config import get_settings

        if request.method in ("POST", "PUT", "PATCH", "DELETE") and "authorization" not in request.headers:
            origin = request.headers.get("origin")
            if origin and not _same_origin(origin, request, get_settings().public_url):
                return JSONResponse({"detail": "bad origin"}, status_code=403)
        return await call_next(request)

    @app.get("/api/health")
    def health():
        return {"ok": True}

    for r in (auth.router, monitoring.router, analytics.router, admin.router, settings.router, photos.router, agent.router,
              toolkit.router):
        app.include_router(r)
    return app


app = create_app()
