"""Демо-режим: правдоподобные данные PBIRS за 30 дней, чтобы попробовать хаб без Report Server.

Запуск: `python -m app.manage demo` (или DEMO_MODE=true при старте — данные создаются, если база ещё пуста).
Ничего не подключается к PBIRS, SQL Server, AD и LLM."""
from __future__ import annotations

import logging
import random
import uuid
from datetime import timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .models import (Alert, CatalogItem, Execution, HostMetric, LocalUser, LogEvent, PbirsServer, Probe, RefreshPlan,
                     RefreshRun, ServiceState, Subscription, utcnow)

log = logging.getLogger("hub.demo")
DEMO_LOGIN = "demo"
DEMO_PASSWORD = "Demo-Password-2026"
HOST = "PBIRS-DEMO01"
USERS = [f"CONTOSO\\{u}" for u in ("alice", "bob", "carol", "dave", "erin", "frank", "grace", "heidi", "ivan", "judy")]

# путь, тип, просмотров в день, среднее время (мс), профиль ошибок
REPORTS = [
    ("/Finance/P&L", "PowerBIReport", 14, 6_000, {"rsErrorOpeningConnection": 0.10}),
    ("/Finance/Budget vs Actual", "PowerBIReport", 6, 3_000, {}),
    ("/Finance/Cash Flow", "Report", 3, 2_500, {}),
    ("/Sales/Pipeline", "PowerBIReport", 18, 4_000, {"rsHttpRuntimeClientDisconnectionError": 0.04}),
    ("/Sales/Regional KPIs", "Report", 9, 22_000, {"rsHttpRuntimeClientDisconnectionError": 0.14}),
    ("/Sales/Commissions", "Report", 4, 5_000, {"rsReportParameterValueNotSet": 0.2}),
    ("/Operations/Inventory", "PowerBIReport", 7, 9_000, {"rsQueryTimeoutExceeded": 0.06}),
    ("/Operations/Deliveries", "Report", 5, 2_000, {}),
    ("/HR/Headcount", "PowerBIReport", 2, 1_800, {}),
    ("/HR/Attrition (old)", "Report", 0, 1_000, {}),
    ("/Marketing/Campaigns 2023", "PowerBIReport", 0, 1_000, {}),
]
FOLDERS = sorted({p.rsplit("/", 1)[0] for p, *_ in REPORTS})

# второй сервер PBIRS (филиал): показать, как хаб следит за несколькими серверами сразу
BRANCH = "branch"
BRANCH_NAME = "Branch office"
BRANCH_HOST = "PBIRS-DEMO02"
BRANCH_REPORTS = [
    ("/Finance/P&L", "PowerBIReport", 5, 7_000, {}),
    ("/Warehouse/Stock levels", "Report", 8, 3_000, {"rsQueryTimeoutExceeded": 0.03}),
    ("/Warehouse/Picking", "PowerBIReport", 4, 2_500, {}),
    ("/Sales/Pipeline", "PowerBIReport", 3, 4_500, {"rsHttpRuntimeClientDisconnectionError": 0.05}),
]


def has_data(db: Session) -> bool:
    return bool(db.scalar(select(func.count()).select_from(Execution)))


def seed(db: Session, days: int = 30, rnd: random.Random | None = None) -> dict:
    """Заполнить базу демо-данными (только если выполнений ещё нет). Возвращает, сколько чего создано."""
    if has_data(db):
        return {"skipped": "в базе уже есть данные"}
    rnd = rnd or random.Random(42)
    now = utcnow().replace(second=0, microsecond=0)
    stats: dict[str, int] = {}

    # каталог и права: всем видно всё через группу CONTOSO\BI Users
    from .monitoring.collectors import sync_catalog

    rows = []
    for f in FOLDERS:
        rows.append({"ItemID": str(uuid.uuid5(uuid.NAMESPACE_URL, f)), "Path": f, "Name": f.rsplit("/", 1)[-1],
                     "Type": 1, "ModifiedDate": now - timedelta(days=400), "UserName": "CONTOSO\\BI Users",
                     "RoleName": "Browser"})
    for path, typ, per_day, *_ in REPORTS:
        rows.append({"ItemID": str(uuid.uuid5(uuid.NAMESPACE_URL, path)), "Path": path, "Name": path.rsplit("/", 1)[-1],
                     "Type": 13 if typ == "PowerBIReport" else 2,
                     "ModifiedDate": now - timedelta(days=(200 if per_day == 0 else rnd.randint(5, 120))),
                     "UserName": "CONTOSO\\BI Users", "RoleName": "Browser"})
    sync_catalog(db, rows, source="sql")
    stats["catalog"] = len(rows)

    # выполнения
    n = 0
    for path, _typ, per_day, avg, errors in REPORTS:
        for d in range(days, -1, -1):
            day = now - timedelta(days=d)
            # отчёт «Inventory» стал медленнее последнюю неделю
            slow = 2.2 if path == "/Operations/Inventory" and d <= 7 else 1.0
            for _ in range(max(0, int(rnd.gauss(per_day, per_day / 3)))):
                start = day.replace(hour=rnd.choice([8, 9, 9, 10, 10, 11, 12, 14, 15, 16, 17]), minute=rnd.randint(0, 59))
                if start > now:
                    continue
                status = "rsSuccess"
                for code, p in errors.items():
                    if rnd.random() < p * (3 if path == "/Finance/P&L" and d <= 4 else 1):
                        status = code
                dur = int(rnd.lognormvariate(0, 0.5) * avg * slow)
                data_ms, proc_ms = int(dur * 0.65), int(dur * 0.2)
                user = rnd.choice(USERS[:3]) if status == "rsReportParameterValueNotSet" else rnd.choice(USERS)
                n += 1
                db.add(Execution(execution_id=uuid.uuid4().hex, item_path=path, user_name=user,
                                 item_action="Render" if path.startswith(("/Finance/Cash", "/Sales/R", "/Sales/C"))
                                 else "QueryData", time_start=start, time_end=start + timedelta(milliseconds=dur),
                                 duration_ms=dur, time_data_ms=data_ms, time_processing_ms=proc_ms,
                                 time_rendering_ms=dur - data_ms - proc_ms, source="Live", status=status,
                                 format="PBIX" if "P&L" in path or "Pipeline" in path else "HTML5",
                                 byte_count=rnd.randint(20_000, 900_000), row_count=rnd.randint(10, 50_000)))
    stats["executions"] = n

    # обновления данных: у «Budget vs Actual» истёк пароль источника
    for path, typ, *_ in REPORTS:
        if typ != "PowerBIReport" or path.startswith(("/HR/Attrition", "/Marketing")):
            continue
        pid = str(uuid.uuid5(uuid.NAMESPACE_DNS, path))
        broken = path == "/Finance/Budget vs Actual"
        msg = ("[DataSource.Error] Microsoft SQL: Login failed for user 'CONTOSO\\svc-finance-ro'. "
               "The password of the account has expired.") if broken else "Completed data refresh"
        for d in range(days, 0, -1):
            t = (now - timedelta(days=d)).replace(hour=3, minute=0)
            ok = not (broken and d <= 3)
            db.add(RefreshRun(id=f"{pid}:{d}", plan_id=pid, item_path=path, owner="CONTOSO\\bi-admin", start_time=t,
                              end_time=t + timedelta(minutes=rnd.randint(2, 15)), status="Completed" if ok else "Failed",
                              ok=ok, message="Completed data refresh" if ok else
                              "Several errors occured during data refresh. Please try again later or contact your "
                              "administrator.",
                              details="" if ok else f"SessionID: {uuid.uuid5(uuid.NAMESPACE_DNS, f'{path}:{d}')}\n"
                              f"[0] -1055784932: {msg}\n"
                              "[1] -1055784932: The command has been canceled.. The exception was raised by the "
                              "IDbCommand interface."))
        db.add(RefreshPlan(id=pid, item_path=path, description="Nightly refresh", owner="CONTOSO\\bi-admin",
                           schedule="Daily at 03:00", last_run=(now - timedelta(days=1)).replace(hour=3, minute=0),
                           last_status=msg, ok=not broken))
    # подписки: одна не доставлена из-за почты
    db.add(Subscription(id=str(uuid.uuid4()), item_path="/Finance/Cash Flow", description="Weekly cash flow to CFO",
                        owner="CONTOSO\\carol", delivery="Email", schedule="Mondays at 07:00", active=True,
                        last_run=now - timedelta(days=2),
                        last_status="Failure sending mail: The SMTP server requires a secure connection.", ok=False))
    db.add(Subscription(id=str(uuid.uuid4()), item_path="/Sales/Regional KPIs", description="Daily KPIs to sales",
                        owner="CONTOSO\\bob", delivery="Email", schedule="Daily at 06:30", active=True,
                        last_run=now - timedelta(hours=5), last_status="Mail sent to sales@contoso.com", ok=True))

    # журналы PBIRS от агента
    from .monitoring import logs

    events = []
    for d in range(4, 0, -1):
        for _ in range(rnd.randint(4, 9)):
            t = (now - timedelta(days=d)).replace(hour=rnd.randint(8, 17), minute=rnd.randint(0, 59))
            events.append(LogEvent(host=HOST, ts=t, level="ERROR", source="ReportServerService",
                                   message=("processing!ReportServer_0-1!1a2c!ERROR: Throwing Microsoft.ReportingServices."
                                            "ReportProcessing.ProcessingAbortedException: An error has occurred during "
                                            "report processing. ---> Microsoft.ReportingServices.ReportProcessing."
                                            "ReportProcessingException: Cannot create a connection to data source "
                                            "'FinanceDW'. ---> System.Data.SqlClient.SqlException: A network-related or "
                                            "instance-specific error occurred while establishing a connection to SQL "
                                            "Server. The server was not found or was not accessible. "
                                            "Report: /Finance/P&L")))
    for d in range(3, 0, -1):
        events.append(LogEvent(host=HOST, ts=(now - timedelta(days=d)).replace(hour=3, minute=4), level="ERROR",
                               source="RSPowerBI", message=("Refresh failed for /Finance/Budget vs Actual: "
                                                            "[DataSource.Error] Microsoft SQL: Login failed for user "
                                                            "'CONTOSO\\svc-finance-ro'.")))
    for _ in range(6):
        t = now - timedelta(hours=rnd.randint(1, 90))
        events.append(LogEvent(host=HOST, ts=t, level="WARN", source="RSHostingService",
                               message="appdomainmanager!DefaultDomain!WARN: Memory pressure: 87% of the configured limit"))
    stats["logs"] = logs.enrich(db, events)

    # сервер: метрики, службы, проверки, оповещения
    for h in range(48, -1, -1):
        t = now - timedelta(hours=h)
        busy = 1.6 if 9 <= t.hour <= 17 else 1.0
        for name, v in (("cpu_percent", min(97, rnd.gauss(28, 8) * busy)), ("memory_used_percent", rnd.gauss(71, 4)),
                        ("memory_available_mb", rnd.gauss(4600, 500)), ("disk_free_percent_c", 23 - h * 0.02),
                        ("disk_free_percent_d", 61.0)):
            db.add(HostMetric(host=HOST, ts=t, name=name, value=round(v, 1)))
        for target in ("api", "portal", "reportserver"):
            db.add(Probe(ts=t, target=target, ok=True, latency_ms=int(rnd.gauss(180, 40))))
    for svc in ("PowerBIReportServer", "SQLSERVERAGENT"):
        db.add(ServiceState(host=HOST, service=svc, status="Running", ts=now))
    db.add(Alert(key="refresh:/Finance/Budget vs Actual", kind="refresh", severity="critical",
                 item_path="/Finance/Budget vs Actual",
                 message="Обновление данных не выполнено: /Finance/Budget vs Actual. Login failed for user "
                         "'CONTOSO\\svc-finance-ro'.", first_at=now - timedelta(days=3), last_at=now - timedelta(days=1)))
    db.add(Alert(key="slow:/Sales/Regional KPIs", kind="slow_report", severity="warning", item_path="/Sales/Regional KPIs",
                 message="Медленный отчёт /Sales/Regional KPIs: p95 48.0 с за час", first_at=now - timedelta(hours=6),
                 last_at=now - timedelta(hours=2)))
    db.commit()
    stats["branch"] = seed_branch(db, days, rnd, now)
    log.warning("demo data created: %s", stats)
    return stats


def seed_branch(db: Session, days: int, rnd: random.Random, now) -> int:
    """Второй сервер: свой каталог (часть путей совпадает с головным), просмотры, агент и проверки доступности."""
    from .monitoring.collectors import sync_catalog

    if db.get(PbirsServer, BRANCH) is None:
        db.add(PbirsServer(id=BRANCH, name=BRANCH_NAME, url="https://pbirs-branch.contoso.local", auth="kerberos",
                           enabled=True, created_by="demo"))
    rows = []
    for f in sorted({p.rsplit("/", 1)[0] for p, *_ in BRANCH_REPORTS}):
        rows.append({"ItemID": str(uuid.uuid5(uuid.NAMESPACE_URL, "branch" + f)), "Path": f,
                     "Name": f.rsplit("/", 1)[-1], "Type": 1, "ModifiedDate": now - timedelta(days=300),
                     "UserName": "CONTOSO\\BI Users", "RoleName": "Browser"})
    for path, typ, *_ in BRANCH_REPORTS:
        rows.append({"ItemID": str(uuid.uuid5(uuid.NAMESPACE_URL, "branch" + path)), "Path": path,
                     "Name": path.rsplit("/", 1)[-1], "Type": 13 if typ == "PowerBIReport" else 2,
                     "ModifiedDate": now - timedelta(days=rnd.randint(5, 90)), "UserName": "CONTOSO\\BI Users",
                     "RoleName": "Browser"})
    sync_catalog(db, rows, source="sql", server=BRANCH)
    n = 0
    for path, _typ, per_day, avg, errors in BRANCH_REPORTS:
        for d in range(days, -1, -1):
            day = now - timedelta(days=d)
            for _ in range(max(0, int(rnd.gauss(per_day, per_day / 3)))):
                start = day.replace(hour=rnd.choice([7, 8, 9, 10, 11, 13, 14, 15]), minute=rnd.randint(0, 59))
                if start > now:
                    continue
                status = next((c for c, p in errors.items() if rnd.random() < p), "rsSuccess")
                dur = int(rnd.lognormvariate(0, 0.5) * avg)
                n += 1
                db.add(Execution(server=BRANCH, execution_id=uuid.uuid4().hex, item_path=path,
                                 user_name=rnd.choice(USERS[5:]), item_action="Render", time_start=start,
                                 time_end=start + timedelta(milliseconds=dur), duration_ms=dur,
                                 time_data_ms=int(dur * 0.6), time_processing_ms=int(dur * 0.25),
                                 time_rendering_ms=dur - int(dur * 0.6) - int(dur * 0.25), source="Live",
                                 status=status, format="HTML5", byte_count=rnd.randint(20_000, 400_000),
                                 row_count=rnd.randint(10, 20_000)))
    for h in range(48, -1, -1):
        t = now - timedelta(hours=h)
        busy = 1.9 if 8 <= t.hour <= 16 else 1.0
        for name, v in (("cpu_percent", min(97, rnd.gauss(35, 9) * busy)), ("memory_used_percent", rnd.gauss(83, 3)),
                        ("memory_available_mb", rnd.gauss(2100, 300)), ("disk_free_percent_c", 14.0)):
            db.add(HostMetric(server=BRANCH, host=BRANCH_HOST, ts=t, name=name, value=round(v, 1)))
        for target in ("api", "portal", "reportserver"):
            ok = not (target == "portal" and h in (6, 7))  # портал филиала дважды не ответил
            db.add(Probe(server=BRANCH, ts=t, target=target, ok=ok, latency_ms=int(rnd.gauss(420, 90)) if ok else 0,
                         error="" if ok else "ConnectTimeout: timed out"))
    db.add(ServiceState(server=BRANCH, host=BRANCH_HOST, service="PowerBIReportServer", status="Running", ts=now))
    db.add(Subscription(server=BRANCH, id=str(uuid.uuid4()), item_path="/Warehouse/Stock levels",
                        description="Daily stock to warehouse leads", owner="CONTOSO\\frank", delivery="Email",
                        schedule="Daily at 06:00", active=True, last_run=now - timedelta(hours=4),
                        last_status="Mail sent to warehouse@contoso.com", ok=True))
    db.commit()
    return n


def ensure_demo_user(db: Session) -> None:
    """Учётка demo с известным паролем (только в демо-режиме)."""
    from .auth.local import hash_password, new_stamp

    u = db.get(LocalUser, DEMO_LOGIN)
    if u is None:
        db.add(LocalUser(username=DEMO_LOGIN, password_hash=hash_password(DEMO_PASSWORD), display_name="Demo Admin",
                         must_change=False, created_by="demo", stamp=new_stamp()))
        db.commit()
