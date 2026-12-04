"""Политики поверх .env: значения из админки в БД, секреты зашифрованы, журнал изменений, «четыре глаза», откат.

Действующие настройки = .env + значения из БД. Все процессы сверяют версию в Redis и подхватывают изменения без
перезапуска; если Redis недоступен — перечитывают БД не реже раза в 10 секунд.
"""
from __future__ import annotations

import base64
import hashlib
import json
import logging
import re
import time
from collections.abc import Callable
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

from pydantic import TypeAdapter

log = logging.getLogger(__name__)
MASK = "••••••••"
VERSION_KEY = "settings:ver"
DB_RECHECK_SECONDS = 10


class PolicyError(ValueError):
    """Жёсткая ошибка: сохранить нельзя (400)."""


@dataclass(frozen=True)
class Field:
    section: str
    label: str
    kind: str = "str"  # str|secret|bool|int|float|list|choice|url|dn|ldap_filter|servers|pem|hosts|text
    help: str = ""
    choices: tuple[str, ...] = ()
    min: float | None = None
    max: float | None = None
    weakens: Callable[[Any, Any], bool] | None = None  # (old, new) → ослабляет ли защиту


def _changed(o, n) -> bool:
    return o != n


def _turned_off(o, n) -> bool:
    return bool(o) and not n


def _turned_on(o, n) -> bool:
    return not o and bool(n)


def _increased(o, n) -> bool:
    return n > o


def _decreased(o, n) -> bool:
    return n < o


def _added(o, n) -> bool:
    return bool(set(n or []) - set(o or []))


# Разделы. group: identity — «Вход и каталог», infra — подключения хаба.
SECTIONS: dict[str, tuple[str, str]] = {
    "oidc": ("Keycloak", "identity"),
    "ldap": ("Active Directory", "identity"),
    "roles": ("Группы и роли", "identity"),
    "ca": ("Сертификаты УЦ", "identity"),
    "local": ("Локальные учётные записи и защита", "identity"),
    "photos": ("Фото сотрудников", "identity"),
    "general": ("Общее", "infra"),
    "pbirs": ("Power BI Report Server", "infra"),
    "alerts": ("Оповещения", "infra"),
    "llm": ("LLM-шлюз", "infra"),
}

EDITABLE: dict[str, Field] = {
    # --- Keycloak
    "oidc_enabled": Field("oidc", "Вход через Keycloak включён", "bool"),
    "oidc_issuer": Field("oidc", "Issuer (адрес realm)", "url", "https://keycloak.corp.local/realms/corp",
                         weakens=_changed),
    "oidc_internal_issuer": Field("oidc", "Внутренний адрес Keycloak", "url",
                                  "Если сервер ходит в Keycloak по другому адресу. iss всё равно сверяется с внешним",
                                  weakens=_changed),
    "oidc_client_id": Field("oidc", "Client ID"),
    "oidc_client_secret": Field("oidc", "Client secret", "secret"),
    "oidc_audience": Field("oidc", "Audience", help="Пусто — client id. Нужен маппер Audience в Keycloak"),
    "oidc_scopes": Field("oidc", "Scopes", help="openid profile email"),
    "ldap_match_claim": Field("oidc", "Claim логина (для сопоставления с AD)",
                              help="preferred_username, email, upn или свой"),
    "ldap_match_attribute": Field("oidc", "Атрибут AD для сопоставления", "choice",
                                  choices=("sAMAccountName", "userPrincipalName", "mail", "objectGUID")),
    "ldap_require_match": Field("oidc", "Вход только при учётке в AD", "bool", weakens=_turned_off),
    "group_source": Field("oidc", "Источник групп", "choice", choices=("ldap", "token", "merge"),
                          help="ldap — только зеркало AD (рекомендуется); token — claim групп из токена; merge — объединение",
                          weakens=lambda o, n: n != "ldap" and o == "ldap"),
    "oidc_groups_claim": Field("oidc", "Claim групп", help="groups (путь /A/B → B)"),
    "mfa_acr_values": Field("oidc", "acr, означающие MFA", "list", "mfa, 2 …"),
    "mfa_amr_values": Field("oidc", "amr, означающие MFA", "list"),
    "oidc_auto_redirect": Field("oidc", "Входить сразу через Keycloak", "bool",
                                help="Все способы входа остаются на /login?local=1"),
    "oidc_button_label": Field("oidc", "Надпись кнопки входа"),

    # --- Active Directory
    "ldap_enabled": Field("ldap", "AD включён (синк зеркала)", "bool"),
    "password_login_enabled": Field("ldap", "Вход паролем домена", "bool"),
    "ldap_servers": Field("ldap", "Контроллеры домена", "servers",
                          "По одному на строку: ldaps://dc1.corp.local:636 (DNS-имя как в сертификате)",
                          weakens=_changed),
    "ldap_start_tls": Field("ldap", "StartTLS (для ldap://)", "bool", weakens=_turned_off),
    "ldap_timeout": Field("ldap", "Тайм-аут, с", "int", min=2, max=60),
    "ldap_bind_dn": Field("ldap", "Сервисная учётка (DN)", "dn"),
    "ldap_bind_password": Field("ldap", "Пароль сервисной учётки", "secret"),
    "ldap_base_dn": Field("ldap", "Base DN", "dn", "DC=corp,DC=local", weakens=_changed),
    "ldap_users_base_dn": Field("ldap", "База поиска пользователей", "dn", "Пусто — Base DN", weakens=_changed),
    "ldap_groups_base_dn": Field("ldap", "База поиска групп", "dn", "Пусто — Base DN", weakens=_changed),
    "ldap_user_filter": Field("ldap", "Фильтр пользователей", "ldap_filter", weakens=_changed),
    "ldap_group_filter": Field("ldap", "Фильтр групп платформы", "ldap_filter",
                               "Пусто — группы с префиксом ниже", weakens=_changed),
    "ldap_group_prefix": Field("ldap", "Префикс групп", weakens=_changed),
    "ldap_nested_strategy": Field("ldap", "Вложенные группы", "choice", choices=("in_chain", "recursive"),
                                  help="in_chain — одним запросом (AD); recursive — обход member (другие LDAP)"),
    "ldap_domain": Field("ldap", "NetBIOS-имя домена", help="Как в правах PBIRS: CORP\\user → CORP"),
    "ldap_login_label": Field("ldap", "Надпись входа паролем"),
    "ldap_sync_minutes": Field("ldap", "Синхронизация каждые, мин", "int", min=1, max=1440),
    "ldap_sync_all_users": Field("ldap", "Синхронизировать всех включённых пользователей", "bool",
                                 help="Для поиска коллег при выдаче доступа"),

    # --- группы и роли
    "admin_group": Field("roles", "Группа AD администраторов", weakens=_changed),
    "admin_ad_group_enabled": Field("roles", "Администраторы по группе AD", "bool",
                                    help="Выключено — только именные администраторы и локальные учётки",
                                    weakens=_turned_on),
    "auditor_group": Field("roles", "Группа AD аудиторов", weakens=_changed),
    "admin_require_mfa": Field("roles", "Администраторам из AD нужен MFA", "bool",
                               help="Не касается локальных учёток", weakens=_turned_off),

    # --- сертификаты УЦ
    "corp_ca_pem": Field("ca", "Сертификаты внутреннего УЦ (PEM)", "pem",
                         "Для Keycloak, LDAPS, PBIRS, LLM, SMTP и фото. Корневые и промежуточные, до 20 штук"),

    # --- локальные учётки и защита
    "local_auth_enabled": Field("local", "Локальные учётные записи включены", "bool",
                                help="Выключение сразу завершает их сессии", weakens=_turned_on),
    "local_min_length": Field("local", "Минимальная длина пароля", "int", min=8, max=128, weakens=_decreased),
    "login_max_failures": Field("local", "Неудачных попыток до блокировки", "int", min=3, max=50, weakens=_increased),
    "login_lock_seconds": Field("local", "Блокировка, с", "int", min=60, max=86400, weakens=_decreased),
    "session_absolute_hours": Field("local", "Сессия живёт, ч", "int", min=1, max=72, weakens=_increased),
    "session_idle_minutes": Field("local", "Бездействие, мин", "int", min=5, max=1440, weakens=_increased),
    "four_eyes": Field("local", "«Четыре глаза» для ослаблений", "bool",
                       help="Ослабление защиты подтверждает другой администратор", weakens=_turned_off),

    # --- фото
    "photos_enabled": Field("photos", "Фото сотрудников включены", "bool"),
    "photo_oidc_claim": Field("photos", "Claim фото в Keycloak", help="picture"),
    "photo_ldap_attributes": Field("photos", "Атрибуты фото в AD", "list", "thumbnailPhoto, jpegPhoto"),
    "photo_allowed_hosts": Field("photos", "Разрешённые серверы фото", "hosts",
                                 "Имя или *.domain, без схемы и порта. Пусто — только сервер Keycloak",
                                 weakens=_added),
    "photo_sync_hours": Field("photos", "Обновлять из AD каждые, ч", "int", "0 — только при входе", min=0, max=720),
    "photo_max_kb": Field("photos", "Предел размера, КБ", "int", min=16, max=5120),

    # --- инфраструктура хаба
    "public_url": Field("general", "Внешний адрес хаба", "url", "https://… — redirect URI Keycloak, ссылки в письмах",
                        weakens=_changed),
    "retention_days": Field("general", "Хранить историю, дней", "int", min=7, max=3650),

    "pbirs_enabled": Field("pbirs", "Сбор данных PBIRS включён", "bool"),
    "pbirs_server_name": Field("pbirs", "Название основного сервера",
                               help="Так он подписан в интерфейсе. Другие серверы добавляются на странице «Серверы»"),
    "pbirs_url": Field("pbirs", "Адрес PBIRS", "url", "https://pbirs.corp.local (без /reports)"),
    "pbirs_auth": Field("pbirs", "Аутентификация", "choice", choices=("kerberos", "ntlm", "none")),
    "pbirs_username": Field("pbirs", "Учётка для NTLM", help="CORP\\svc-pbirs-hub"),
    "pbirs_password": Field("pbirs", "Пароль для NTLM", "secret"),
    "pbirs_sql_dsn": Field("pbirs", "Строка подключения к ReportServer", "secret",
                           "DRIVER={ODBC Driver 18 for SQL Server};SERVER=…;DATABASE=ReportServer;UID=…;PWD=…;Encrypt=yes"),
    "pbirs_ignore_principals": Field("pbirs", "Не давать видимость через", "list"),
    "pbirs_ignore_group_names": Field("pbirs", "Не учитывать группы", "list"),

    "smtp_host": Field("alerts", "SMTP-сервер"),
    "smtp_port": Field("alerts", "SMTP-порт", "int", min=1, max=65535),
    "smtp_user": Field("alerts", "SMTP-логин"),
    "smtp_password": Field("alerts", "SMTP-пароль", "secret"),
    "smtp_from": Field("alerts", "Отправитель"),
    "alert_emails": Field("alerts", "Получатели", "list"),
    "alert_webhook_url": Field("alerts", "Вебхук", "secret", "Teams / Mattermost / свой сервис"),
    "alert_slow_report_p95_seconds": Field("alerts", "Медленный отчёт: p95 больше, с", "float", min=1, max=3600),
    "alert_cpu_percent": Field("alerts", "CPU больше, %", "float", min=10, max=100),
    "alert_language": Field("alerts", "Язык писем и вебхуков", "choice", choices=("ru", "en")),

    "llm_enabled": Field("llm", "LLM-шлюз включён", "bool"),
    "llm_base_url": Field("llm", "Адрес OpenAI-совместимого API", "url", "http://llm.corp.local:8000/v1"),
    "llm_api_key": Field("llm", "API-ключ", "secret"),
    "llm_models": Field("llm", "Разрешённые модели", "list", "Пусто — любые"),
    "llm_default_model": Field("llm", "Модель по умолчанию"),
    "llm_fallback_enabled": Field("llm", "Запасная LLM для анализа включена", "bool",
                                  "Если внутренняя LLM не настроена или не ответила. Данные отчётов уйдут этому провайдеру",
                                  weakens=lambda o, n: bool(n) and not o),
    "llm_fallback_provider": Field("llm", "Провайдер запасной LLM", "choice", choices=("anthropic", "openai"),
                                   help="openai — любой OpenAI-совместимый API"),
    "llm_fallback_base_url": Field("llm", "Адрес запасной LLM", "url", "Пусто — адрес провайдера по умолчанию"),
    "llm_fallback_api_key": Field("llm", "API-ключ запасной LLM", "secret"),
    "llm_fallback_model": Field("llm", "Модель запасной LLM", help="Пусто — claude-opus-5-5 для anthropic"),
    "llm_fallback_mask": Field("llm", "Скрывать логины, серверы и адреса", "bool",
                               "Перед отправкой в запасную LLM заменять их метками, в ответе — возвращать обратно",
                               weakens=_turned_off),
}

_override: ContextVar[Any] = ContextVar("settings_override", default=None)
_cache: dict[str, Any] = {"ver": None, "settings": None, "base": None, "at": 0.0}


# ------------------------------------------------------------------ шифрование
def _fernet():
    from cryptography.fernet import Fernet

    from .config import base_settings

    key = base_settings().hub_secret_key
    if not key:
        raise PolicyError("HUB_SECRET_KEY не задан в .env — секреты нельзя сохранить")
    return Fernet(base64.urlsafe_b64encode(hashlib.sha256(key.encode()).digest()))


def _encrypt(value: Any) -> str:
    return _fernet().encrypt(json.dumps(value, ensure_ascii=False).encode()).decode()


def _decrypt(token: str) -> Any:
    return json.loads(_fernet().decrypt(token.encode()))


def secrets_ready() -> bool:
    from .config import base_settings

    return bool(base_settings().hub_secret_key)


# ------------------------------------------------------------------ чтение
def _db_values() -> dict[str, Any]:
    from .db import session_scope
    from .models import SettingValue

    out: dict[str, Any] = {}
    with session_scope() as db:
        for row in db.query(SettingValue).all():
            if row.key not in EDITABLE:
                continue
            try:
                out[row.key] = _decrypt(row.value) if row.secret else json.loads(row.value)
            except Exception as e:  # noqa: BLE001  ключ потерян — работаем по .env и пишем ошибку
                log.error("setting %s cannot be read (HUB_SECRET_KEY changed?): %s", row.key, type(e).__name__)
    return out


def _version() -> str | None:
    try:
        from .redis_client import get_redis

        return get_redis().get(VERSION_KEY) or "0"
    except Exception:  # noqa: BLE001
        return None


def effective(base):
    """Действующие настройки: override в контексте → кэш по версии → .env + БД."""
    o = _override.get()
    if o is not None:
        return o
    ver = _version()
    now = time.monotonic()
    if _cache["base"] is base and _cache["settings"] is not None:
        if ver is not None and _cache["ver"] == ver:
            return _cache["settings"]
        if ver is None and now - _cache["at"] < DB_RECHECK_SECONDS:  # Redis недоступен: БД раз в 10 с
            return _cache["settings"]
    try:
        values = _db_values()
    except Exception:  # noqa: BLE001  БД ещё не готова — работаем на .env
        return _cache["settings"] if _cache.get("base") is base and _cache["settings"] else base
    try:
        merged = base.model_copy(update=values)
    except Exception as e:  # noqa: BLE001
        log.error("settings overlay failed: %s", e)
        merged = base
    _cache.update(ver=ver, settings=merged, base=base, at=now)
    return merged


@contextmanager
def use_settings(settings):
    """Временно подменить настройки только в этом запросе (проверка с несохранёнными значениями)."""
    token = _override.set(settings)
    try:
        yield settings
    finally:
        _override.reset(token)


def bump_version() -> None:
    _cache["ver"] = None
    _cache["at"] = 0.0
    try:
        from .redis_client import get_redis

        r = get_redis()
        r.incr(VERSION_KEY)
        for k in ("oidc:meta", "oidc:jwks"):
            r.delete(k)
    except Exception as e:  # noqa: BLE001
        log.warning("settings version bump failed (Redis): %s", e)


def current():
    from .config import get_settings

    return _override.get() if _override.get() is not None else get_settings()


# ------------------------------------------------------------------ проверка значений
def _annotation(key: str):
    from .config import Settings

    return Settings.model_fields[key].annotation


_DN = re.compile(r"^(?:[A-Za-z][\w-]*=(?:\\.|[^,\\])+)(?:\s*,\s*[A-Za-z][\w-]*=(?:\\.|[^,\\])+)*$")
_HOST = re.compile(r"^(\*\.)?[A-Za-z0-9](?:[A-Za-z0-9-]{0,62})(?:\.[A-Za-z0-9-]{1,63})*$")


def coerce(key: str, value: Any) -> Any:
    f = EDITABLE[key]
    if f.kind in ("list", "servers", "hosts") and isinstance(value, str):
        value = [x.strip() for x in value.replace(",", "\n").splitlines() if x.strip()]
    if f.kind in ("str", "secret", "url", "dn", "ldap_filter", "pem", "text") and value is None:
        value = ""
    if isinstance(value, str) and f.kind not in ("pem",):
        value = value.strip()
    try:
        v = TypeAdapter(_annotation(key)).validate_python(value)
    except Exception as e:  # noqa: BLE001
        raise PolicyError(f"{f.label}: недопустимое значение") from e
    if f.kind in ("int", "float"):
        if (f.min is not None and v < f.min) or (f.max is not None and v > f.max):
            raise PolicyError(f"{f.label}: допустимо от {f.min:g} до {f.max:g}")
    elif f.kind == "url" and v:
        u = urlsplit(v)
        if u.scheme not in ("http", "https") or not u.hostname:
            raise PolicyError(f"{f.label}: нужен адрес вида https://имя")
        v = v.rstrip("/")
    elif f.kind == "dn" and v and not _DN.match(v):
        raise PolicyError(f"{f.label}: не похоже на DN (CN=…,OU=…,DC=…)")
    elif f.kind == "ldap_filter" and v and not (v.startswith("(") and v.endswith(")") and v.count("(") == v.count(")")):
        raise PolicyError(f"{f.label}: фильтр LDAP должен быть в скобках, скобки парные")
    elif f.kind == "servers":
        for url in v:
            u = urlsplit(url)
            if u.scheme not in ("ldap", "ldaps") or not u.hostname:
                raise PolicyError(f"{f.label}: {url} — нужен ldaps://имя:636 или ldap://имя:389 со StartTLS")
    elif f.kind == "hosts":
        for h in v:
            if "://" in h or ":" in h or "/" in h or not _HOST.match(h):
                raise PolicyError(f"{f.label}: «{h}» — только имя сервера или *.domain, без схемы и порта")
    elif f.kind == "pem":
        from .tls import PemError, parse_pem

        try:
            parse_pem(v)
        except PemError as e:
            raise PolicyError(f"Сертификаты УЦ: {e}") from e
        v = v.strip()
    return v


def candidate(changes: dict[str, Any], base=None):
    """Действующие (сохранённые) настройки + изменения формы. Маска секрета = взять сохранённый."""
    from .config import base_settings

    cur = base if base is not None else current()
    locked = set(base_settings().policy_locked)
    upd = {}
    for k, v in changes.items():
        if k not in EDITABLE:
            raise PolicyError(f"Параметр {k} нельзя менять из админки")
        if EDITABLE[k].kind == "secret" and v == MASK:
            continue
        nv = coerce(k, v)
        if nv == getattr(cur, k):
            continue
        if k in locked:
            raise PolicyError(f"{EDITABLE[k].label}: заблокировано в .env (POLICY_LOCKED)")
        upd[k] = nv
    return cur.model_copy(update=upd), upd


def hard_errors(s) -> list[str]:
    """Состояния, которые нельзя сохранить даже принудительно."""
    errs = []
    if not (s.local_auth_enabled or s.oidc_enabled or (s.ldap_enabled and s.password_login_enabled)):
        errs.append("Не включён ни один способ входа")
    plain = [u for u in s.ldap_servers if u.lower().startswith("ldap://")]
    if plain and not s.ldap_start_tls and s.ldap_enabled:
        errs.append("ldap:// без StartTLS запрещён: используйте ldaps:// или включите StartTLS")
    if s.ldap_enabled and (not s.ldap_servers or not (s.ldap_base_dn or s.ldap_users_base_dn)):
        errs.append("AD включён без контроллеров или базы поиска")
    if s.oidc_enabled and not (s.oidc_issuer and s.oidc_client_id):
        errs.append("Keycloak включён без issuer или client id")
    return errs


def weakening_keys(cur, upd: dict[str, Any]) -> list[str]:
    out = []
    for k, v in upd.items():
        w = EDITABLE[k].weakens
        if w is not None and w(getattr(cur, k), v):
            out.append(k)
    return out


def _show(key: str, value: Any) -> Any:
    if EDITABLE[key].kind == "secret":
        return MASK if value else ""
    if EDITABLE[key].kind == "pem":
        from .tls import PemError, parse_pem

        try:
            return f"{len(parse_pem(value))} сертификат(ов)"
        except PemError:
            return "?"
    return value


def diff(cur, upd: dict[str, Any]) -> dict:
    return {k: {"old": _show(k, getattr(cur, k)), "new": _show(k, v)} for k, v in upd.items()}


# ------------------------------------------------------------------ запись
def _stored(db) -> dict[str, Any]:
    from .models import SettingValue

    out = {}
    for r in db.query(SettingValue).all():
        try:
            out[r.key] = _decrypt(r.value) if r.secret else json.loads(r.value)
        except Exception:  # noqa: BLE001
            pass
    return out


def _write(db, values: dict[str, Any], actor: str, delete: set[str] = frozenset()) -> None:
    from .models import SettingValue, utcnow

    for k, v in values.items():
        secret = EDITABLE[k].kind == "secret"
        row = db.get(SettingValue, k) or SettingValue(key=k)
        row.value = _encrypt(v) if secret else json.dumps(v, ensure_ascii=False)
        row.secret, row.updated_by, row.updated_at = secret, actor, utcnow()
        db.merge(row)
    for k in delete:
        row = db.get(SettingValue, k)
        if row is not None:
            db.delete(row)


def _payload(db, cur, upd: dict[str, Any]) -> str:
    stored = _stored(db)
    data = {k: {"had": k in stored, "old": stored.get(k), "new": v, "old_effective": getattr(cur, k)}
            for k, v in upd.items()}
    return _encrypt(data)


def record(db, cur, upd: dict[str, Any], actor: str, reason: str, *, status: str, weakening: bool, forced: bool):
    from .models import PolicyChange

    ch = PolicyChange(actor=actor, reason=reason, keys=sorted(upd), diff=diff(cur, upd),
                      payload=_payload(db, cur, upd), status=status, weakening=weakening, forced=forced)
    db.add(ch)
    if status == "applied":
        _write(db, upd, actor)
    db.commit()
    if status == "applied":
        bump_version()
    return ch


def approve(db, change_id: int, actor: str):
    from .models import PolicyChange, utcnow

    ch = db.get(PolicyChange, change_id)
    if ch is None or ch.status != "pending":
        raise PolicyError("Заявка не найдена или уже рассмотрена")
    if ch.actor == actor:
        raise PermissionError("Свою заявку подтверждает другой администратор")
    data = _decrypt(ch.payload)
    cur = current()
    stale = [k for k, d in data.items() if getattr(cur, k) != d["old_effective"]]
    ch.decided_by, ch.decided_at = actor, utcnow()
    if stale:
        ch.status = "stale"
        db.commit()
        raise PolicyError("Заявка устарела: значения уже изменили (" + ", ".join(stale) + ")")
    _, upd = candidate({k: d["new"] for k, d in data.items()}, base=cur)
    errs = hard_errors(cur.model_copy(update=upd))
    if errs:
        raise PolicyError("; ".join(errs))
    _write(db, {k: d["new"] for k, d in data.items()}, ch.actor)
    ch.status = "applied"
    db.commit()
    bump_version()
    return ch


def reject(db, change_id: int, actor: str):
    from .models import PolicyChange, utcnow

    ch = db.get(PolicyChange, change_id)
    if ch is None or ch.status != "pending":
        raise PolicyError("Заявка не найдена или уже рассмотрена")
    ch.status, ch.decided_by, ch.decided_at = "rejected", actor, utcnow()
    db.commit()
    return ch


def rollback_values(db, change_id: int) -> tuple[dict, set]:
    """Что записать и что удалить, чтобы вернуть значения до изменения."""
    from .models import PolicyChange

    ch = db.get(PolicyChange, change_id)
    if ch is None or ch.status != "applied":
        raise PolicyError("Откатить можно только применённое изменение")
    data = _decrypt(ch.payload)
    write = {k: d["old"] for k, d in data.items() if d["had"]}
    delete = {k for k, d in data.items() if not d["had"]}
    return write, delete


def apply_rollback(db, change_id: int, actor: str, reason: str):
    from .models import PolicyChange, utcnow

    ch = db.get(PolicyChange, change_id)
    write, delete = rollback_values(db, change_id)
    cur = current()
    from .config import base_settings

    target = {**{k: getattr(base_settings(), k) for k in delete}, **write}
    errs = hard_errors(cur.model_copy(update=target))
    if errs:
        raise PolicyError("Откат невозможен: " + "; ".join(errs))
    entry = PolicyChange(actor=actor, reason=reason or f"откат #{change_id}", keys=sorted(target),
                         diff=diff(cur, target), payload=_payload(db, cur, target), status="applied")
    db.add(entry)
    _write(db, write, actor, delete)
    ch.status, ch.decided_by, ch.decided_at = "rolled_back", actor, utcnow()
    db.commit()
    bump_version()
    return entry


def reset(db, keys: list[str] | None = None, actor: str = "", reason: str = "") -> int:
    """Удалить значения из админки — начинают действовать значения .env."""
    from .config import base_settings
    from .models import PolicyChange, SettingValue

    q = db.query(SettingValue)
    if keys:
        q = q.filter(SettingValue.key.in_(keys))
    rows = [r for r in q.all() if r.key in EDITABLE]
    if rows:
        cur = current()
        target = {r.key: getattr(base_settings(), r.key) for r in rows}
        db.add(PolicyChange(actor=actor or "cli", reason=reason or "сброс к .env", keys=sorted(target),
                            diff=diff(cur, target), payload=_payload(db, cur, target), status="applied"))
        for r in rows:
            db.delete(r)
    db.commit()
    bump_version()
    return len(rows)


def describe(db) -> dict:
    """Для админки: разделы с полями, значениями (секреты — маской), источником и последним изменением."""
    from .config import base_settings
    from .models import PolicyChange, SettingValue

    s = current()
    base = base_settings()
    stored = {r.key: r for r in db.query(SettingValue).all()}
    env_set = set(base.model_fields_set)
    locked = set(base.policy_locked)
    last: dict[str, dict] = {}
    for ch in db.query(PolicyChange).filter(PolicyChange.status.in_(("applied", "rolled_back")))\
            .order_by(PolicyChange.id.desc()).limit(300):
        for k in ch.keys or []:
            if k in EDITABLE:
                sec = EDITABLE[k].section
                last.setdefault(sec, {"at": ch.created_at.isoformat(), "by": ch.actor, "reason": ch.reason})
    sections = []
    for sec, (title, group) in SECTIONS.items():
        fields = []
        for k, f in EDITABLE.items():
            if f.section != sec:
                continue
            v = getattr(s, k)
            if f.kind == "secret":
                v = MASK if v else ""
            source = "admin" if k in stored else ("env" if k in env_set else "default")
            fields.append({"key": k, "label": f.label, "kind": f.kind, "help": f.help, "choices": list(f.choices),
                           "min": f.min, "max": f.max, "value": v, "source": source, "locked": k in locked,
                           "env_value": _show(k, getattr(base, k)) if source == "admin" else None,
                           "updated_by": stored[k].updated_by if k in stored else None,
                           "updated_at": stored[k].updated_at.isoformat() if k in stored else None})
        sections.append({"id": sec, "title": title, "group": group, "fields": fields, "last_change": last.get(sec)})
    return {"sections": sections}


# обратная совместимость с версией 0.1 (тесты, manage)
def save(db, changes: dict[str, Any], actor: str, reason: str = "изменение из админки") -> list[str]:
    cur = current()
    cand, upd = candidate(changes, base=cur)
    errs = hard_errors(cand)
    if errs:
        raise PolicyError("; ".join(errs))
    if upd:
        record(db, cur, upd, actor, reason, status="applied", weakening=bool(weakening_keys(cur, upd)), forced=False)
    return sorted(upd)
