from __future__ import annotations

from collections.abc import Iterator
from functools import lru_cache

from sqlalchemy import create_engine
from sqlalchemy.engine import Engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from .config import base_settings as get_settings


class Base(DeclarativeBase):
    pass


@lru_cache
def get_engine() -> Engine:
    url = get_settings().database_url
    kwargs = {"pool_pre_ping": True}
    if url.startswith("sqlite"):
        kwargs = {"connect_args": {"check_same_thread": False}}
    return create_engine(url, **kwargs)


@lru_cache
def _factory() -> sessionmaker[Session]:
    return sessionmaker(bind=get_engine(), expire_on_commit=False)


def session_scope() -> Session:
    return _factory()()


def get_db() -> Iterator[Session]:
    db = session_scope()
    try:
        yield db
    finally:
        db.close()


# Новые столбцы в существующих таблицах (create_all их не добавляет). Только добавление, данные не трогаем.
_ADDED_COLUMNS = {
    "local_users": {"stamp": "VARCHAR(32) DEFAULT ''"},
    "audit_log": {"prev_hash": "VARCHAR(64) DEFAULT ''", "hash": "VARCHAR(64) DEFAULT ''"},
    "log_events": {"item_path": "VARCHAR(850) DEFAULT ''", "cause": "VARCHAR(32) DEFAULT ''",
                   "digest": "VARCHAR(40) DEFAULT ''"},
    "refresh_runs": {"details": "TEXT DEFAULT ''"},
}
# 0.9: несколько серверов PBIRS — у данных появился столбец server, существующие строки относятся к основному
_SERVER_DDL = "VARCHAR(32) NOT NULL DEFAULT 'default'"
for _t in ("pbirs_items", "pbirs_acl", "executions", "refresh_runs", "refresh_plans", "subscriptions", "probes",
           "host_metrics", "service_states", "log_events", "alerts", "api_tokens"):
    _ADDED_COLUMNS.setdefault(_t, {})["server"] = _SERVER_DDL
# первичные ключи с учётом сервера: GUID элементов совпадают у серверов, развёрнутых из копии одной базы
_SERVER_PKS = {
    "pbirs_items": ("server", "item_id"),
    "pbirs_acl": ("server", "item_id", "principal", "role"),
    "refresh_runs": ("server", "id"),
    "refresh_plans": ("server", "id"),
    "subscriptions": ("server", "id"),
}
_ADDED_INDEXES = {
    "ix_executions_server": ("executions", "server"),
    "ix_probes_server": ("probes", "server"),
    "ix_log_events_server": ("log_events", "server"),
    "ix_log_events_item_path": ("log_events", "item_path"),
    "ix_log_events_cause": ("log_events", "cause"),
    "ix_log_events_digest": ("log_events", "digest"),
}


def _upgrade(engine: Engine) -> None:
    from sqlalchemy import inspect, text

    insp = inspect(engine)
    with engine.begin() as conn:
        for table, cols in _ADDED_COLUMNS.items():
            if not insp.has_table(table):
                continue
            have = {c["name"] for c in insp.get_columns(table)}
            for name, ddl in cols.items():
                if name not in have:
                    conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {name} {ddl}"))
        for name, (table, col) in _ADDED_INDEXES.items():
            if insp.has_table(table):
                conn.execute(text(f"CREATE INDEX IF NOT EXISTS {name} ON {table} ({col})"))
        if engine.dialect.name == "postgresql":
            for table, cols in _SERVER_PKS.items():
                if not insp.has_table(table):
                    continue
                pk = insp.get_pk_constraint(table)
                if "server" not in (pk.get("constrained_columns") or []):
                    if pk.get("name"):
                        conn.execute(text(f'ALTER TABLE {table} DROP CONSTRAINT "{pk["name"]}"'))
                    conn.execute(text(f"ALTER TABLE {table} ADD PRIMARY KEY ({', '.join(cols)})"))
        if engine.dialect.name == "postgresql" and insp.has_table("local_users"):
            conn.execute(text("ALTER TABLE local_users ALTER COLUMN password_hash DROP NOT NULL"))


def _append_only(engine: Engine) -> None:
    """Журнал аудита только на добавление: UPDATE/DELETE запрещены триггером (PostgreSQL)."""
    from sqlalchemy import text

    if engine.dialect.name != "postgresql":
        return
    with engine.begin() as conn:
        conn.execute(text("""
            CREATE OR REPLACE FUNCTION audit_log_append_only() RETURNS trigger AS $$
            BEGIN RAISE EXCEPTION 'audit_log is append-only'; END $$ LANGUAGE plpgsql"""))
        conn.execute(text("DROP TRIGGER IF EXISTS audit_log_no_change ON audit_log"))
        conn.execute(text("""CREATE TRIGGER audit_log_no_change BEFORE UPDATE OR DELETE OR TRUNCATE ON audit_log
                             FOR EACH STATEMENT EXECUTE FUNCTION audit_log_append_only()"""))


def create_all() -> None:
    from . import models  # noqa: F401

    engine = get_engine()
    if engine.dialect.name == "postgresql":  # две копии стартуют одновременно: схему создаёт одна
        from sqlalchemy import text

        with engine.begin() as conn:
            conn.execute(text("SELECT pg_advisory_xact_lock(7311001)"))
            Base.metadata.create_all(conn)
    else:
        Base.metadata.create_all(engine)
    _upgrade(engine)
    _append_only(engine)
