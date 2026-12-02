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


def audit_verify(db):
    from .audit import verify_chain
    from .monitoring.alerts import raise_alert

    res = verify_chain(db)
    if not res["ok"]:
        raise_alert(db, "audit:chain", "audit", "critical", f"Цепочка журнала аудита нарушена: {res}")
    return res


def with_client(fn):
    def run(db):
        client = PbirsClient()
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
    pbirs = lambda s: s.pbirs_enabled  # noqa: E731
    always = lambda s: True  # noqa: E731
    jobs = [
        ("catalog", c.sync_catalog_auto, lambda s: s.catalog_interval, pbirs),
        ("ad_sync", directory.full_sync, lambda s: s.ldap_sync_minutes * 60, lambda s: s.ldap_enabled),
        ("executions", c.collect_executions, lambda s: s.executions_interval, pbirs),
        ("refreshes", with_client(c.collect_refreshes), lambda s: s.refresh_interval, pbirs),
        ("subscriptions", with_client(c.collect_subscriptions), lambda s: s.refresh_interval, pbirs),
        ("probe", with_client(c.probe_all), lambda s: s.probe_interval, pbirs),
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
