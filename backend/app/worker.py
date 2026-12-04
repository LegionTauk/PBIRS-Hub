"""Контейнер worker: сборщики и синк по расписанию.  Запуск: python -m app.worker"""
from __future__ import annotations

import logging
import time
from datetime import UTC, datetime

from apscheduler.schedulers.blocking import BlockingScheduler

from . import photos
from .auth import directory
from .config import get_settings
from .db import create_all, session_scope
from .monitoring import collectors as c
from .pbirs import servers
from .pbirs.rest import PbirsClient

log = logging.getLogger("worker")


def job(name: str, fn, interval, enabled):
    """Запуск по расписанию с интервалом и включением из настроек (меняются в админке без перезапуска)."""
    state = {"last": 0.0, "skipped": False}

    def run():
        s = get_settings()
        if not enabled(s):
            if not state["skipped"]:
                log.info("%s: выключено в настройках, пропускаю", name)
                state["skipped"] = True
            return
        state["skipped"] = False
        if time.monotonic() - state["last"] < interval(s):
            return
        state["last"] = time.monotonic()
        with session_scope() as db:
            res = c.run_collector(db, name, lambda: fn(db))
            log.info("%s: %s", name, res)
    run.__name__ = run.__qualname__ = name
    return run


def per_server(name: str, fn, interval):
    """Сборщик для каждого включённого сервера PBIRS: свой интервал, своё состояние (executions@id) и курсор.
    Серверы опрашиваются по очереди; сбой одного не мешает остальным."""
    last: dict[str, float] = {}

    def run():
        s = get_settings()
        with session_scope() as db:
            cfgs = servers.active(db)
            for cfg in cfgs:
                if time.monotonic() - last.get(cfg.id, 0.0) < interval(s):
                    continue
                last[cfg.id] = time.monotonic()
                res = c.run_collector(db, servers.collector_name(name, cfg.id), lambda: fn(db, cfg))
                log.info("%s@%s: %s", name, cfg.id, res)
    run.__name__ = run.__qualname__ = name
    return run


def audit_verify(db):
    from .audit import verify_chain
    from .monitoring.alerts import raise_alert

    res = verify_chain(db)
    if not res["ok"]:
        raise_alert(db, "audit:chain", "audit", "critical", f"Цепочка журнала аудита нарушена: {res}")
    return res


def with_client(fn):
    def run(db, cfg):
        client = PbirsClient(server=cfg)
        try:
            return fn(db, client)
        finally:
            client.close()
    return run


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    logging.getLogger("apscheduler").setLevel(logging.WARNING)  # тик каждые 20 с не засоряет журнал
    create_all()
    sched = BlockingScheduler(timezone="UTC", job_defaults={"coalesce": True, "max_instances": 1})
    always = lambda s: True  # noqa: E731
    pbirs_jobs = [  # на каждом включённом сервере PBIRS
        ("catalog", lambda db, cfg: c.sync_catalog_auto(db, server=cfg), lambda s: s.catalog_interval),
        ("executions", lambda db, cfg: c.collect_executions(db, server=cfg), lambda s: s.executions_interval),
        ("refreshes", with_client(c.collect_refreshes), lambda s: s.refresh_interval),
        ("subscriptions", with_client(c.collect_subscriptions), lambda s: s.refresh_interval),
        ("probe", with_client(c.probe_all), lambda s: s.probe_interval),
    ]
    for name, fn, interval in pbirs_jobs:
        sched.add_job(per_server(name, fn, interval), "interval", seconds=20, id=name, next_run_time=datetime.now(UTC))
    jobs = [
        ("ad_sync", directory.full_sync, lambda s: s.ldap_sync_minutes * 60, lambda s: s.ldap_enabled),
        ("rules", c.evaluate_rules, lambda s: 60, always),
        ("photos", photos.sync_from_ad, lambda s: max(1, s.photo_sync_hours) * 3600,
         lambda s: s.photos_enabled and s.ldap_enabled and s.photo_sync_hours > 0),
        ("audit_verify", audit_verify, lambda s: 24 * 3600, always),
        ("cleanup", c.cleanup, lambda s: 6 * 3600, always),
    ]
    for name, fn, interval, enabled in jobs:
        sched.add_job(job(name, fn, interval, enabled), "interval", seconds=20, id=name, next_run_time=datetime.now(UTC))
    sched.start()


if __name__ == "__main__":
    main()
