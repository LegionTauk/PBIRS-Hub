"""Серверы PBIRS, за которыми следит хаб.

Основной сервер (id «default») задаётся настройками pbirs_* в админке, как и раньше. Дополнительные серверы
хранятся в таблице pbirs_servers (пароль NTLM и строка подключения к ReportServer зашифрованы). У всех данных
мониторинга есть столбец server, поэтому один хаб показывает серверы вместе и по отдельности."""
from __future__ import annotations

import re
from dataclasses import dataclass, replace

from sqlalchemy import select
from sqlalchemy.orm import Session

DEFAULT = "default"
ID_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,30}[a-z0-9])?$")
AUTH = ("kerberos", "ntlm", "none")


@dataclass(frozen=True)
class ServerConfig:
    id: str
    name: str
    url: str
    auth: str = "kerberos"
    username: str = ""
    password: str = ""
    sql_dsn: str = ""
    ca_file: str = ""
    enabled: bool = True

    @property
    def is_default(self) -> bool:
        return self.id == DEFAULT

    def public(self) -> dict:
        """Без секретов: для API и журнала."""
        return {"id": self.id, "name": self.name, "url": self.url, "auth": self.auth, "username": self.username,
                "enabled": self.enabled, "default": self.is_default, "has_password": bool(self.password),
                "has_sql": bool(self.sql_dsn)}


def default_config(s=None) -> ServerConfig:
    from ..config import get_settings

    s = s or get_settings()
    return ServerConfig(id=DEFAULT, name=s.pbirs_server_name or "PBIRS", url=s.pbirs_url, auth=s.pbirs_auth,
                        username=s.pbirs_username, password=s.pbirs_password, sql_dsn=s.pbirs_sql_dsn,
                        ca_file=s.pbirs_ca_file, enabled=s.pbirs_enabled)


def _from_row(row) -> ServerConfig:
    from ..settings_store import _decrypt

    sec: dict = {}
    if row.secrets:
        try:
            sec = _decrypt(row.secrets)
        except Exception:  # noqa: BLE001  ключ сменили — сервер виден, но без секретов
            sec = {}
    return ServerConfig(id=row.id, name=row.name, url=row.url, auth=row.auth, username=row.username,
                        password=sec.get("password", ""), sql_dsn=sec.get("sql_dsn", ""), enabled=row.enabled)


def extra_configs(db: Session) -> list[ServerConfig]:
    from ..models import PbirsServer

    return [_from_row(r) for r in db.scalars(select(PbirsServer).order_by(PbirsServer.name))]


def all_configs(db: Session) -> list[ServerConfig]:
    """Основной и дополнительные серверы, включённые и выключенные."""
    return [default_config(), *extra_configs(db)]


def active(db: Session) -> list[ServerConfig]:
    """Серверы, с которых сборщики собирают данные. В демо-режиме — ни одного."""
    from ..config import get_settings

    if get_settings().demo_mode:
        return []
    return [c for c in all_configs(db) if c.enabled]


def get(db: Session, sid: str) -> ServerConfig | None:
    if sid == DEFAULT:
        return default_config()
    from ..models import PbirsServer

    row = db.get(PbirsServer, sid)
    return _from_row(row) if row is not None else None


def names(db: Session) -> dict[str, str]:
    return {c.id: c.name for c in all_configs(db)}


def collector_name(base: str, sid: str) -> str:
    """Имя состояния сборщика: у основного сервера — как раньше (executions), у остальных — executions@id."""
    return base if sid == DEFAULT else f"{base}@{sid}"


def alert_key(sid: str, key: str) -> str:
    """Ключ оповещения: у основного сервера — как раньше, чтобы открытые оповещения не задвоились."""
    return key if sid == DEFAULT else f"{sid}:{key}"


def with_secrets(cfg: ServerConfig, password: str | None = None, sql_dsn: str | None = None) -> ServerConfig:
    return replace(cfg, password=cfg.password if password is None else password,
                   sql_dsn=cfg.sql_dsn if sql_dsn is None else sql_dsn)
