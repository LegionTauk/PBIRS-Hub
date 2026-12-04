"""Живые проверки подключений. Вызываются с несохранёнными значениями (settings_store.use_settings) — теми же
функциями, что вход, ничего не сохраняя. Результат — шаги ✓/✕ с деталями и временем."""
from __future__ import annotations

import re
import time
from typing import Any

import httpx

from .config import get_settings
from .tls import context, humanize


class Steps:
    def __init__(self):
        self.items: list[dict] = []
        self._t = time.perf_counter()

    def add(self, step: str, ok: bool, detail: str = "", warn: bool = False) -> bool:
        ms = int((time.perf_counter() - self._t) * 1000)
        self.items.append({"step": step, "ok": ok, "warn": warn and ok, "detail": detail, "ms": ms})
        self._t = time.perf_counter()
        return ok

    @property
    def ok(self) -> bool:
        return all(x["ok"] for x in self.items)


def _err(e: BaseException) -> str:
    return re.sub(r"(PWD|Password)=[^;]*", r"\1=***", humanize(e), flags=re.I)


# ------------------------------------------------------------------ Keycloak
def keycloak(st: Steps) -> None:
    s = get_settings()
    base = (s.oidc_internal_issuer or s.oidc_issuer).rstrip("/")
    try:
        r = httpx.get(f"{base}/.well-known/openid-configuration", timeout=8, verify=context(s.oidc_ca_file))
        r.raise_for_status()
        meta = r.json()
    except Exception as e:  # noqa: BLE001
        st.add("Discovery отвечает", False, f"{base}: {_err(e)}")
        return
    st.add("Discovery отвечает", True, base)
    if not st.add("Issuer совпадает", meta.get("issuer") == s.oidc_issuer,
                  meta.get("issuer", "") if meta.get("issuer") == s.oidc_issuer
                  else f"Keycloak отдаёт {meta.get('issuer')}, в настройках {s.oidc_issuer}"):
        return
    missing = [k for k in ("authorization_endpoint", "token_endpoint", "jwks_uri", "end_session_endpoint")
               if not meta.get(k)]
    st.add("Есть authorization / token / jwks / end_session", not missing, ", ".join(missing) or "все четыре")
    st.add("PKCE S256", "S256" in (meta.get("code_challenge_methods_supported") or ["S256"]),
           "поддерживается" if "S256" in (meta.get("code_challenge_methods_supported") or ["S256"]) else "нет S256")

    def internal(url: str) -> str:
        if s.oidc_internal_issuer and url.startswith(s.oidc_issuer):
            return s.oidc_internal_issuer + url[len(s.oidc_issuer):]
        return url

    try:
        jw = httpx.get(internal(meta["jwks_uri"]), timeout=8, verify=context(s.oidc_ca_file)).json()
        sig = [k for k in jw.get("keys", []) if k.get("use", "sig") == "sig" and k.get("alg", "RS256") in
               ("RS256", "ES256", "PS256")]
        st.add("В JWKS есть ключи подписи", bool(sig), f"{len(sig)} ключ(ей)")
    except Exception as e:  # noqa: BLE001
        st.add("В JWKS есть ключи подписи", False, _err(e))
    try:
        r = httpx.post(internal(meta["token_endpoint"]), data={"grant_type": "client_credentials"},
                       auth=(s.oidc_client_id, s.oidc_client_secret), timeout=8, verify=context(s.oidc_ca_file))
        body: dict[str, Any] = r.json() if "json" in r.headers.get("content-type", "") else {}
        err = body.get("error", "")
        if r.status_code == 200 or err == "unauthorized_client":
            st.add("Client ID и секрет принимаются", True, "Keycloak принял учётные данные клиента")
        elif err == "invalid_client":
            st.add("Client ID и секрет принимаются", False,
                   f"неверный client id или секрет ({body.get('error_description', err)})")
        else:
            st.add("Client ID и секрет принимаются", False, f"HTTP {r.status_code} {err} {body.get('error_description', '')}")
    except Exception as e:  # noqa: BLE001
        st.add("Client ID и секрет принимаются", False, _err(e))


# ------------------------------------------------------------------ AD
def ad(st: Steps, login: str = "", password: str = "") -> None:
    from ldap3.utils.conv import escape_filter_chars

    from .auth import directory

    s = get_settings()
    if not s.ldap_servers:
        st.add("Контроллеры", False, "список пуст")
        return
    any_ok = False
    for url in s.ldap_servers:
        try:
            conn = directory.bind(directory.server(url), s.ldap_bind_dn, s.ldap_bind_password)
            if conn is None:
                st.add(f"{url}: TLS и bind сервисной учётки", False, "неверный DN или пароль сервисной учётки")
                continue
            conn.unbind()
            any_ok = st.add(f"{url}: TLS и bind сервисной учётки", True, "сертификат принят, вход выполнен") or any_ok
        except Exception as e:  # noqa: BLE001
            st.add(f"{url}: TLS и bind сервисной учётки", False, _err(e.__cause__ or e))
    if not any_ok:
        return
    conn = directory.service_connection()
    try:
        conn.search(directory.users_base(), s.ldap_user_filter, attributes=["sAMAccountName"], size_limit=5)
        users = [e for e in conn.response if e.get("type") == "searchResEntry"]
        st.add("Поиск пользователей", bool(users), f"база {directory.users_base()}, найдено ≥{len(users)}"
               if users else f"в {directory.users_base()} по фильтру никого")
        conn.search(directory.groups_base(), directory.platform_group_filter(), attributes=["sAMAccountName", "cn"],
                    size_limit=200)
        groups = [str(e["attributes"].get("sAMAccountName") or e["attributes"].get("cn"))
                  for e in conn.response if e.get("type") == "searchResEntry"]
        st.add("Группы платформы", bool(groups), f"{len(groups)}: " + ", ".join(groups[:12]) if groups
               else "не найдено ни одной")
        if s.admin_ad_group_enabled:
            st.add("Среди них группа администраторов", s.admin_group.lower() in {g.lower() for g in groups},
                   s.admin_group)
        if login:
            u = directory.find_user(conn, login)
            if u is None:
                st.add(f"Сотрудник {login}", False, "не найден (или найдено несколько)")
            else:
                st.add(f"Сотрудник {login}", u.enabled, f"{u.display_name or u.sam}, {'включён' if u.enabled else 'отключён в AD'}")
                g = directory.groups_of(conn, u.dn)
                st.add("Группы сотрудника", True, ", ".join(g[:20]) or "нет")
                if password:
                    try:
                        directory.authenticate(login, password)
                        st.add("Вход паролем", True, "пароль верный (сессия не создана)")
                    except directory.AuthFailed:
                        st.add("Вход паролем", False, "неверный пароль")
        _ = escape_filter_chars
    finally:
        conn.unbind()


# ------------------------------------------------------------------ прочие подключения
def pbirs(st: Steps, server=None) -> None:
    from .pbirs.rest import PbirsClient

    c = PbirsClient(server=server)
    try:
        for target in ("api", "portal"):
            ok, ms, err = c.probe(target)
            st.add(f"PBIRS {target}", ok, err or f"{ms} мс")
        if st.items[0]["ok"]:
            info = c.api("System")
            st.add("Версия", True, str(info.get("ProductVersion") or info.get("ProductName", "")))
    finally:
        c.close()


def sql(st: Steps, server=None) -> None:
    import socket

    from .pbirs import catalogdb

    dsn = server.sql_dsn if server is not None else get_settings().pbirs_sql_dsn
    host, port, instance = catalogdb.server_of(dsn)
    if not host:
        st.add("Строка подключения", False, "нет SERVER=")
        return
    try:
        ip = socket.getaddrinfo(host, None)[0][4][0]
        st.add("DNS", True, f"{host} → {ip}")
    except OSError as e:
        st.add("DNS", False, f"{host}: имя не разрешается из контейнера ({e})")
        return
    if port is None and instance:
        st.add("Порт", True, f"именованный экземпляр {instance}: порт определит SQL Browser (UDP 1434); "
                             "если подключение зависает, укажите SERVER=host,порт", warn=True)
    else:
        try:
            socket.create_connection((host, port or 1433), timeout=5).close()
            st.add("TCP", True, f"{host}:{port or 1433} открыт")
        except OSError as e:
            st.add("TCP", False, f"{host}:{port or 1433} недоступен ({e}): межсетевой экран или неверный порт")
            return
    try:
        conn_cm = catalogdb.connect(dsn)
        conn = conn_cm.__enter__()
    except Exception as e:  # noqa: BLE001
        st.add("Подключение к ReportServer", False, catalogdb.explain(e))
        return
    try:
        st.add("Подключение к ReportServer", True)
        cur = conn.cursor()
        denied = []
        for obj in ("Catalog", "ExecutionLog3", "PolicyUserRole", "Users", "Roles"):
            try:
                cur.execute(f"SELECT TOP (1) 1 FROM dbo.{obj}")
                cur.fetchall()
            except Exception as e:  # noqa: BLE001
                denied.append(obj if "permission" in str(e).lower() or "229" in str(e) else f"{obj}: {catalogdb.explain(e)}")
        if denied:
            st.add("Права на чтение", False, "нет SELECT на " + ", ".join(denied)
                   + " — выполните скрипт из «Настройки → PBIRS → Что настроить на SQL Server»")
            return
        st.add("Права на чтение", True, "Catalog, ExecutionLog3, PolicyUserRole, Users, Roles")
        cur.execute("SELECT COUNT(*) FROM dbo.Catalog")
        st.add("Каталог", True, f"{cur.fetchone()[0]} объектов")
        cur.execute("SELECT COUNT(*) FROM dbo.ExecutionLog3 WHERE TimeStart > DATEADD(day, -1, SYSDATETIME())")
        n = cur.fetchone()[0]
        st.add("ExecutionLog3", True, f"{n} запусков за сутки")
        try:
            cur.execute("SELECT Name, CAST(Value AS nvarchar(50)) FROM dbo.ConfigurationInfo "
                        "WHERE Name IN ('EnableExecutionLogging', 'ExecutionLogDaysKept')")
            cfg = {r[0]: r[1] for r in cur.fetchall()}
            if str(cfg.get("EnableExecutionLogging", "True")).lower() != "true":
                st.add("Журнал выполнений PBIRS", False, "выключен (EnableExecutionLogging=False): включите в свойствах "
                       "сервера отчётов → «Ведение журнала», иначе просмотров и ошибок не будет")
            elif cfg:
                st.add("Журнал выполнений PBIRS", True, f"включён, PBIRS хранит {cfg.get('ExecutionLogDaysKept', '?')} дн.")
        except Exception:  # noqa: BLE001  ConfigurationInfo — необязательное право
            pass
    finally:
        conn_cm.__exit__(None, None, None)


def llm(st: Steps) -> None:
    s = get_settings()
    if s.llm_enabled:
        try:
            headers = {"Authorization": f"Bearer {s.llm_api_key}"} if s.llm_api_key else {}
            r = httpx.get(f"{s.llm_base_url.rstrip('/')}/models", headers=headers, timeout=15, verify=context())
            r.raise_for_status()
            models = [m.get("id") for m in r.json().get("data", [])]
            st.add("Внутренняя LLM: модели", True, f"{len(models)}: " + ", ".join(models[:10]))
            if s.llm_models:
                missing = [m for m in s.llm_models if m not in models]
                st.add("Разрешённые модели", not missing,
                       "все доступны" if not missing else "нет на сервере: " + ", ".join(missing))
        except Exception as e:  # noqa: BLE001
            st.add("Внутренняя LLM", False, f"{type(e).__name__}: {str(e)[:300]}")
    else:
        st.add("Внутренняя LLM", True, "выключена", warn=True)
    if not s.llm_fallback_enabled:
        st.add("Запасная LLM", True, "выключена: без внутренней LLM анализ отчётов строится по правилам", warn=True)
        return
    from . import llm as llm_mod

    chain, reasons = llm_mod.providers()
    fb = next((p for p in chain if p.name == "fallback"), None)
    if not fb:
        st.add("Запасная LLM", False, "; ".join(reasons))
        return
    try:
        if fb.kind == "anthropic":
            import anthropic

            client = anthropic.Anthropic(api_key=fb.api_key or None, base_url=fb.base_url or None, timeout=15,
                                         max_retries=0, http_client=anthropic.DefaultHttpxClient(verify=context()))
            info = client.models.retrieve(fb.model)
            st.add("Запасная LLM", True, f"Anthropic, модель {info.id} доступна"
                   + (", логины и адреса скрываются" if fb.mask else ", данные уходят без маскирования"), warn=not fb.mask)
        else:
            r = httpx.get(f"{fb.base_url.rstrip('/')}/models", timeout=15, verify=context(),
                          headers={"Authorization": f"Bearer {fb.api_key}"} if fb.api_key else {})
            r.raise_for_status()
            ids = [m.get("id") for m in r.json().get("data", [])]
            st.add("Запасная LLM", fb.model in ids or not ids,
                   f"модель {fb.model} " + ("доступна" if fb.model in ids or not ids else "не найдена в списке моделей"))
    except Exception as e:  # noqa: BLE001
        st.add("Запасная LLM", False, f"{type(e).__name__}: {str(e)[:300]}")


def alerts(st: Steps) -> None:
    import smtplib

    s = get_settings()
    if s.smtp_host:
        with smtplib.SMTP(s.smtp_host, s.smtp_port, timeout=10) as smtp:
            smtp.starttls(context=context())
            if s.smtp_user:
                smtp.login(s.smtp_user, s.smtp_password)
        st.add("SMTP", True, f"{s.smtp_host}:{s.smtp_port}, TLS")
    if s.alert_webhook_url:
        r = httpx.post(s.alert_webhook_url, json={"text": "PBIRS Hub: проверка вебхука"}, timeout=10, verify=context())
        st.add("Вебхук", r.status_code < 400, f"HTTP {r.status_code}")
    if not st.items:
        st.add("Оповещения", False, "не задан ни SMTP-сервер, ни вебхук")


def photo(st: Steps, login: str = "", value: str = "") -> dict:
    """Фото: по логину из AD (с превью) и/или по значению picture."""
    import base64

    from . import photos
    from .auth import directory

    preview = None
    if login:
        conn = directory.service_connection()
        try:
            u = directory.find_user(conn, login)
            if u is None:
                st.add(f"Фото в AD: {login}", False, "сотрудник не найден")
            else:
                data = photos.ad_photo(conn, dn=u.dn)
                if data is None:
                    st.add(f"Фото в AD: {login}", False, "атрибуты пусты: " + ", ".join(get_settings().photo_ldap_attributes))
                else:
                    try:
                        ct = photos.check_image(data)
                        st.add(f"Фото в AD: {login}", True, f"{ct}, {len(data) // 1024} КБ")
                        preview = f"data:{ct};base64,{base64.b64encode(data).decode()}"
                    except photos.PhotoError as e:
                        st.add(f"Фото в AD: {login}", False, str(e))
        finally:
            conn.unbind()
    if value:
        try:
            data, ct = photos.from_value(value)
            st.add("Значение picture", True, f"скачается: {ct}, {len(data) // 1024} КБ")
            preview = preview or f"data:{ct};base64,{base64.b64encode(data).decode()}"
        except photos.PhotoError as e:
            st.add("Значение picture", False, str(e))
    if not st.items:
        st.add("Фото", False, "укажите логин или значение picture")
    return {"preview": preview}


TESTS = {"oidc": keycloak, "ldap": ad, "pbirs": pbirs, "sql": sql, "llm": llm, "alerts": alerts}


def run(kind: str, **kw) -> dict:
    st = Steps()
    extra: dict = {}
    try:
        if kind == "photos":
            extra = photo(st, **kw)
        else:
            TESTS[kind](st, **kw) if kw else TESTS[kind](st)
    except Exception as e:  # noqa: BLE001
        st.add("Подключение", False, _err(e))
    return {"ok": st.ok, "steps": st.items, **extra}
