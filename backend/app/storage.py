"""Сколько места занимает хаб и принудительная очистка истории (журналы, выполнения, метрики …)."""
from __future__ import annotations

import os
import shutil
from datetime import timedelta

from sqlalchemy import delete, func, select, text
from sqlalchemy.orm import Session

from .models import Alert, Execution, HostMetric, LlmUsage, LogEvent, Probe, RefreshRun, SyncRun, utcnow

# Что можно чистить: ключ → (название, модель, столбец времени, таблица, доп. условие)
KINDS: dict[str, tuple] = {
    "logs": ("Журналы PBIRS от агента", LogEvent, LogEvent.ts, "log_events", None),
    "executions": ("Журнал выполнений отчётов (посещения, ошибки)", Execution, Execution.time_start, "executions", None),
    "metrics": ("Метрики сервера (CPU, память, диски)", HostMetric, HostMetric.ts, "host_metrics", None),
    "probes": ("Проверки доступности PBIRS", Probe, Probe.ts, "probes", None),
    "refreshes": ("История обновлений данных", RefreshRun, RefreshRun.start_time, "refresh_runs", None),
    "alerts": ("Закрытые оповещения", Alert, Alert.last_at, "alerts", Alert.resolved.is_(True)),
    "llm": ("Учёт запросов к LLM", LlmUsage, LlmUsage.ts, "llm_usage", None),
    "sync": ("История синхронизаций", SyncRun, SyncRun.started_at, "sync_runs", None),
}
# Журнал аудита не чистится никогда (только добавление, цепочка хешей).
OTHER_TABLES = {"audit_log": "Журнал аудита (не чистится)", "user_photos": "Фото сотрудников",
                "pbirs_items": "Каталог отчётов", "pbirs_acl": "Права на отчёты",
                "directory_users": "Сотрудники из AD", "directory_memberships": "Членство в группах AD"}


def _db_sizes(db: Session) -> tuple[int | None, dict[str, int]]:
    """Размер базы и таблиц в байтах (с индексами)."""
    dialect = db.bind.dialect.name
    if dialect == "postgresql":
        total = db.scalar(text("SELECT pg_database_size(current_database())"))
        rows = db.execute(text("SELECT relname, pg_total_relation_size(relid) FROM pg_catalog.pg_statio_user_tables"))
        return int(total or 0), {r[0]: int(r[1]) for r in rows}
    if dialect == "sqlite":
        path = db.bind.url.database
        total = os.path.getsize(path) if path and os.path.exists(path) else None
        try:
            rows = db.execute(text("SELECT name, SUM(pgsize) FROM dbstat GROUP BY name"))
            return total, {r[0]: int(r[1]) for r in rows}
        except Exception:  # noqa: BLE001  dbstat есть не во всех сборках SQLite
            db.rollback()
            return total, {}
    return None, {}


def _redis() -> dict | None:
    try:
        from .redis_client import get_redis

        info = get_redis().info("memory")
        return {"used": int(info.get("used_memory", 0)), "peak": int(info.get("used_memory_peak", 0)),
                "max": int(info.get("maxmemory", 0)) or None}
    except Exception:  # noqa: BLE001
        return None


def usage(db: Session) -> dict:
    total, sizes = _db_sizes(db)
    items = []
    for key, (label, model, col, table, extra) in KINDS.items():
        q = select(func.count(), func.min(col))
        if extra is not None:
            q = q.where(extra)
        n, oldest = db.execute(q.select_from(model)).one()
        items.append({"key": key, "label": label, "table": table, "rows": int(n or 0), "bytes": sizes.get(table),
                      "oldest": oldest.isoformat() if oldest else None})
    other = [{"table": t, "label": label, "bytes": sizes.get(t)} for t, label in OTHER_TABLES.items()]
    disk = None
    try:
        du = shutil.disk_usage("/")
        disk = {"total": du.total, "used": du.used, "free": du.free}
    except OSError:
        pass
    from .config import get_settings

    return {"database": {"bytes": total, "dialect": db.bind.dialect.name}, "items": items, "other": other,
            "redis": _redis(), "disk": disk, "retention_days": get_settings().retention_days}


def purge(db: Session, kinds: list[str], older_than_days: int, vacuum: str = "") -> dict:
    """Удалить записи старше N дней (0 — все) и, по желанию, вернуть место: vacuum = '' | 'analyze' | 'full'."""
    unknown = [k for k in kinds if k not in KINDS]
    if unknown or not kinds:
        raise ValueError("неизвестный вид данных: " + ", ".join(unknown or ["(пусто)"]))
    cutoff = utcnow() - timedelta(days=older_than_days)
    before, _ = _db_sizes(db)
    deleted: dict[str, int] = {}
    for k in kinds:
        _, model, col, _, extra = KINDS[k]
        stmt = delete(model).where(col < cutoff) if older_than_days > 0 else delete(model)
        if extra is not None:
            stmt = stmt.where(extra)
        deleted[k] = int(db.execute(stmt).rowcount or 0)
    db.commit()
    if vacuum and db.bind.dialect.name == "postgresql":
        tables = [KINDS[k][3] for k in kinds]
        with db.bind.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
            for t in tables:
                conn.execute(text(f"VACUUM {'FULL ' if vacuum == 'full' else ''}ANALYZE {t}"))
    elif vacuum == "full" and db.bind.dialect.name == "sqlite":
        with db.bind.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
            conn.execute(text("VACUUM"))
    after, _ = _db_sizes(db)
    return {"deleted": deleted, "total": sum(deleted.values()), "db_before": before, "db_after": after}
