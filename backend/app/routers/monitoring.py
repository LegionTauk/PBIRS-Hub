"""API мониторинга. Все выборки по отчётам фильтруются по видимости пользователя на сервере."""
from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import case, func, select
from sqlalchemy.orm import Session

from ..auth.deps import require_access, require_auditor
from ..auth.principal import Principal
from ..db import get_db
from ..models import (Alert, CatalogItem, CollectorState, Execution, HostMetric, LogEvent, Probe, RefreshPlan,
                      RefreshRun, ServiceState, Subscription, SyncRun, utcnow)
from ..monitoring.analysis import analyze, classify
from ..monitoring import logs, recommend, refresh_details
from ..pbirs.visibility import filter_column, in_scope, visible_paths

router = APIRouter(prefix="/api", tags=["monitoring"])
OK_STATUS = "rsSuccess"


def _dt(v):
    return v.isoformat() if v else None


def _since(hours: int):
    return utcnow() - timedelta(hours=hours)


@router.get("/overview")
def overview(hours: int = Query(24, ge=1, le=24 * 90), p: Principal = Depends(require_access),
             db: Session = Depends(get_db)):
    vis = visible_paths(db, p)
    since = _since(hours)
    ex = filter_column(select(
        func.count(func.distinct(Execution.execution_id)),
        func.count(func.distinct(Execution.user_name)),
        func.sum(case((Execution.status != OK_STATUS, 1), else_=0)),
    ).where(Execution.time_start >= since), Execution.item_path, vis)
    views, users, errors = db.execute(ex).one()
    refresh_failed = db.scalar(filter_column(select(func.count()).select_from(RefreshPlan)
                                             .where(RefreshPlan.ok.is_(False)), RefreshPlan.item_path, vis))
    subs_failed = db.scalar(filter_column(select(func.count()).select_from(Subscription)
                                          .where(Subscription.ok.is_(False), Subscription.active.is_(True)),
                                          Subscription.item_path, vis))
    alerts_q = select(func.count()).select_from(Alert).where(Alert.resolved.is_(False))
    if vis is not None:
        alerts_q = filter_column(alerts_q, Alert.item_path, vis)
    reports = db.scalar(filter_column(select(func.count()).select_from(CatalogItem)
                                      .where(CatalogItem.type.in_(["Report", "PowerBIReport", "MobileReport",
                                                                   "LinkedReport"])), CatalogItem.path, vis))
    result = {
        "hours": hours,
        "reports": reports or 0,
        "views": views or 0,
        "users": users or 0,
        "errors": int(errors or 0),
        "refresh_failed": refresh_failed or 0,
        "subscriptions_failed": subs_failed or 0,
        "open_alerts": db.scalar(alerts_q) or 0,
        "timeline": timeline(db, vis, since, hours),
        "server": None,
    }
    if p.is_auditor:
        result["server"] = server_status(db)
    return result


def timeline(db: Session, vis, since, hours: int) -> list[dict]:
    """Выполнения и ошибки по часам (или по дням для длинных периодов)."""
    step = 3600 if hours <= 72 else 86400
    rows = db.execute(filter_column(select(Execution.time_start, Execution.status)
                                    .where(Execution.time_start >= since), Execution.item_path, vis)).all()
    buckets: dict[int, list[int]] = {}
    for ts, status in rows:
        k = int(ts.timestamp()) // step * step
        b = buckets.setdefault(k, [0, 0])
        b[0] += 1
        b[1] += status != OK_STATUS
    return [{"t": datetime.fromtimestamp(k, timezone.utc).isoformat(), "executions": v[0], "errors": v[1]}
            for k, v in sorted(buckets.items())]


def server_status(db: Session) -> dict:
    probes = {}
    for target in ("api", "portal", "reportserver"):
        last = db.scalar(select(Probe).where(Probe.target == target).order_by(Probe.ts.desc(), Probe.id.desc())
                         .limit(1))
        if last:
            probes[target] = {"ok": last.ok, "latency_ms": last.latency_ms, "error": last.error, "ts": _dt(last.ts)}
    services = [{"host": s.host, "service": s.service, "status": s.status, "ts": _dt(s.ts)}
                for s in db.scalars(select(ServiceState))]
    collectors = [{"name": c.name, "ok": c.ok, "last_run": _dt(c.last_run), "error": c.error}
                  for c in db.scalars(select(CollectorState))]
    return {"probes": probes, "services": services, "collectors": collectors}


REPORT_TYPES = ["Report", "PowerBIReport", "MobileReport", "LinkedReport", "ExcelWorkbook"]


def _period(days: int, date_from: date | None, date_to: date | None) -> tuple[datetime, datetime]:
    """Период: явные даты (включительно) или последние N дней."""
    until = (datetime.combine(date_to, time.min, timezone.utc) + timedelta(days=1)) if date_to else utcnow()
    since = datetime.combine(date_from, time.min, timezone.utc) if date_from else until - timedelta(days=days)
    if since >= until:
        raise HTTPException(400, "Начало периода должно быть раньше конца")
    if until - since > timedelta(days=366):
        raise HTTPException(400, "Период не больше года")
    return since, until


def _catalog_meta(db: Session) -> dict:
    last = db.scalar(select(SyncRun).where(SyncRun.kind == "catalog", SyncRun.ok.is_(True))
                     .order_by(SyncRun.id.desc()).limit(1))
    st = db.get(CollectorState, "catalog")
    return {"items": db.scalar(select(func.count()).select_from(CatalogItem)) or 0,
            "synced_at": _dt(last.finished_at) if last else None,
            "source": (last.stats or {}).get("source", "sql") if last else None,
            "error": st.error if st is not None and not st.ok else ""}


@router.get("/reports")
def reports(days: int = Query(7, ge=1, le=366), date_from: date | None = None, date_to: date | None = None,
            q: str = "", type: str = "", folder: str = "", errors_only: bool = False,
            slow_ms: int = Query(0, ge=0), min_views: int = Query(0, ge=0), used: str = Query("", pattern="^(|used|unused)$"),
            p: Principal = Depends(require_access), db: Session = Depends(get_db)):
    vis = visible_paths(db, p)
    since, until = _period(days, date_from, date_to)
    items_q = filter_column(select(CatalogItem).where(CatalogItem.type.notin_(["Folder", "DataSource"])),
                            CatalogItem.path, vis)
    items = {it.path: it for it in db.scalars(items_q.order_by(CatalogItem.path).limit(5000))}
    in_period = (Execution.time_start >= since) & (Execution.time_start < until)
    ok_dur = case((Execution.status == OK_STATUS, Execution.duration_ms), else_=None)
    stats = {r[0]: r[1:] for r in db.execute(filter_column(select(
        Execution.item_path,
        func.count(func.distinct(Execution.execution_id)),
        func.count(func.distinct(Execution.user_name)),
        func.avg(ok_dur), func.min(ok_dur), func.max(ok_dur),
        func.count(func.distinct(case((Execution.status != OK_STATUS, Execution.execution_id), else_=None))),
        func.max(Execution.time_start),
    ).where(in_period).group_by(Execution.item_path), Execution.item_path, vis)).all()}
    top_err: dict[str, tuple[str, int]] = {}
    for path, status, n in db.execute(filter_column(select(Execution.item_path, Execution.status, func.count())
                                                    .where(in_period, Execution.status != OK_STATUS)
                                                    .group_by(Execution.item_path, Execution.status),
                                                    Execution.item_path, vis)).all():
        if n > top_err.get(path, ("", 0))[1]:
            top_err[path] = (status, n)
    plans = {pl.item_path: pl for pl in db.scalars(filter_column(select(RefreshPlan), RefreshPlan.item_path, vis))}
    recs: dict[str, list[dict]] = {}
    for r in recommend.build(db, vis, since, until)["recommendations"]:
        recs.setdefault(r["path"], []).append(r)
    out = []
    for path in sorted(set(items) | set(stats)):  # отчёты из журнала тоже показываем, если каталог не загружен
        it = items.get(path)
        st = stats.get(path, (0, 0, None, None, None, 0, None))
        views, errs = st[0], st[5]
        typ = it.type if it else ""
        if q and q.lower() not in path.lower():
            continue
        if type and typ != type:
            continue
        if folder and not in_scope(path, [folder]):
            continue
        if errors_only and not errs:
            continue
        if slow_ms and (st[4] or 0) < slow_ms:
            continue
        if min_views and views < min_views:
            continue
        if used == "used" and not views or used == "unused" and views:
            continue
        if not it and not views:
            continue
        pl = plans.get(path)
        te = top_err.get(path)
        out.append({
            "path": path, "name": it.name if it else path.rsplit("/", 1)[-1], "type": typ,
            "in_catalog": it is not None, "modified_at": _dt(it.modified_at) if it else None,
            "views": views, "users": st[1], "avg_ms": int(st[2] or 0), "min_ms": int(st[3] or 0),
            "max_ms": int(st[4] or 0), "errors": int(errs or 0),
            "error_rate": round(errs / views * 100, 1) if views else 0.0,
            "top_error": {**classify(te[0]), "count": te[1]} if te else None, "last_view": _dt(st[6]),
            "refresh": {"ok": pl.ok, "last_run": _dt(pl.last_run), "status": pl.last_status} if pl else None,
            "issues": [{"priority": r["priority"], "kind": r["kind"], "title": r["title"]} for r in recs.get(path, [])
                       if r["priority"] != "info"],
        })
    return {"days": days, "from": _dt(since), "to": _dt(until - timedelta(seconds=1)), "items": out[:3000], "total": len(out),
            "catalog": _catalog_meta(db)}


def _check_path(db: Session, p: Principal, path: str) -> None:
    vis = visible_paths(db, p)
    if vis is not None and path not in vis:
        raise HTTPException(404, "not found")


@router.get("/reports/detail")
def report_detail(path: str, days: int = Query(30, ge=1, le=366), date_from: date | None = None,
                  date_to: date | None = None, p: Principal = Depends(require_access), db: Session = Depends(get_db)):
    _check_path(db, p, path)
    since, until = _period(days, date_from, date_to)
    item = db.scalar(select(CatalogItem).where(CatalogItem.path == path))
    period = (Execution.item_path == path, Execution.time_start >= since, Execution.time_start < until)
    rows = [_exec(e) for e in db.scalars(select(Execution).where(*period)
                                         .order_by(Execution.time_start.desc()).limit(50000))]
    analytics = analyze(rows)
    diag = diagnosis(db, p, path, rows, since, until)
    recs = recommend.build(db, {path}, since, until)  # доступ к отчёту уже проверен
    users = db.execute(select(Execution.user_name, func.count(func.distinct(Execution.execution_id)),
                              func.max(Execution.time_start),
                              func.count(func.distinct(case((Execution.status != OK_STATUS, Execution.execution_id),
                                                            else_=None))))
                       .where(*period)
                       .group_by(Execution.user_name).order_by(func.count(func.distinct(Execution.execution_id)).desc())
                       .limit(200)).all()
    return {
        "item": {"path": path, "name": item.name if item else path.rsplit("/", 1)[-1],
                 "type": item.type if item else ""},
        "from": _dt(since), "to": _dt(until - timedelta(seconds=1)),
        "analytics": analytics,
        "diagnosis": diag,
        "recommendations": recs["recommendations"],
        "executions": rows[:500],
        "error_executions": [r for r in rows if r["status"] != OK_STATUS][:200],
        "users": [{"user": u, "views": n, "last": _dt(t), "errors": e} for u, n, t, e in users],
        "refreshes": [_run(r) for r in db.scalars(select(RefreshRun).where(RefreshRun.item_path == path)
                                                  .order_by(RefreshRun.start_time.desc()).limit(100))],
        "subscriptions": [_sub(s) for s in db.scalars(select(Subscription).where(Subscription.item_path == path))],
    }


def diagnosis(db: Session, p: Principal, path: str, rows: list[dict], since, until) -> dict:
    """Анализ журналов PBIRS по отчёту и сообщений неудачных обновлений данных."""
    msgs = failed_refresh_texts(db, path, since, until)
    times = [datetime.fromisoformat(r["start"]) for r in rows if r["status"] != OK_STATUS and r["start"]]
    # записи, где отчёт назван явно, видят все, у кого есть доступ к отчёту; ошибки сервера рядом по времени
    # без упоминания отчёта — только администраторы и аудиторы (там могут быть чужие отчёты)
    events = logs.report_logs(db, path, since, until, times, include_unlinked=p.sees_everything)
    res = logs.analyze(events, path, logs.agent_status(db), list(msgs))
    res["recent"] = [logs.event_dict(e, path) for e in events[:20]]
    return res


def failed_refresh_texts(db: Session, path: str, since, until, limit: int = 200) -> list[str]:
    """Тексты упавших обновлений отчёта за период: сообщение и полный текст ошибки (первая ошибка — первой,
    чтобы разбор причин опирался на первопричину, а не на «команда отменена»)."""
    out = []
    for r in db.scalars(select(RefreshRun).where(RefreshRun.item_path == path, RefreshRun.ok.is_(False),
                                                 RefreshRun.start_time >= since, RefreshRun.start_time < until)
                        .order_by(RefreshRun.start_time.desc()).limit(limit)):
        root = refresh_details.root_error(r.details)
        out.append("\n".join(x for x in (root, r.message, r.details) if x))
    return out


def _exec(e: Execution) -> dict:
    return {"execution_id": e.execution_id, "user": e.user_name, "action": e.item_action, "start": _dt(e.time_start),
            "duration_ms": e.duration_ms, "data_ms": e.time_data_ms, "processing_ms": e.time_processing_ms,
            "rendering_ms": e.time_rendering_ms, "status": e.status, "format": e.format, "source": e.source,
            "rows": e.row_count, "path": e.item_path}


def _run(r: RefreshRun) -> dict:
    return {"id": r.id, "path": r.item_path, "start": _dt(r.start_time), "end": _dt(r.end_time), "status": r.status,
            "ok": r.ok, "message": r.message, "details": r.details, "session_id": refresh_details.session_id(r.details),
            "error": refresh_details.root_error(r.details), "owner": r.owner,
            "cause": None if r.ok else refresh_details.diagnose_run(r.message, r.details)}


def _sub(s: Subscription) -> dict:
    return {"id": s.id, "path": s.item_path, "description": s.description, "owner": s.owner, "delivery": s.delivery,
            "schedule": s.schedule, "active": s.active, "last_run": _dt(s.last_run), "last_status": s.last_status,
            "ok": s.ok}


@router.get("/usage")
def usage(days: int = Query(30, ge=1, le=180), p: Principal = Depends(require_access), db: Session = Depends(get_db)):
    """Кто что открывает: топ пользователей и отчётов."""
    vis = visible_paths(db, p)
    since = _since(days * 24)
    views = func.count(func.distinct(Execution.execution_id))
    top_users = db.execute(filter_column(select(Execution.user_name, views, func.count(func.distinct(Execution.item_path)))
                                         .where(Execution.time_start >= since), Execution.item_path, vis)
                           .group_by(Execution.user_name).order_by(views.desc()).limit(50)).all()
    top_reports = db.execute(filter_column(select(Execution.item_path, views, func.count(func.distinct(Execution.user_name)))
                                           .where(Execution.time_start >= since), Execution.item_path, vis)
                             .group_by(Execution.item_path).order_by(views.desc()).limit(50)).all()
    unused_q = filter_column(select(CatalogItem.path, CatalogItem.type).where(
        CatalogItem.type.in_(["Report", "PowerBIReport", "MobileReport"]),
        ~CatalogItem.path.in_(select(Execution.item_path).where(Execution.time_start >= since))),
        CatalogItem.path, vis)
    return {
        "days": days,
        "top_users": [{"user": u, "views": v, "reports": r} for u, v, r in top_users],
        "top_reports": [{"path": pth, "views": v, "users": u} for pth, v, u in top_reports],
        "unused": [{"path": pth, "type": t} for pth, t in db.execute(unused_q.order_by(CatalogItem.path).limit(500))],
    }


@router.get("/refreshes")
def refreshes(failed_only: bool = False, p: Principal = Depends(require_access), db: Session = Depends(get_db)):
    vis = visible_paths(db, p)
    q = filter_column(select(RefreshPlan), RefreshPlan.item_path, vis)
    if failed_only:
        q = q.where(RefreshPlan.ok.is_(False))
    plans = [{"id": pl.id, "path": pl.item_path, "description": pl.description, "owner": pl.owner,
              "schedule": pl.schedule, "last_run": _dt(pl.last_run), "last_status": pl.last_status, "ok": pl.ok}
             for pl in db.scalars(q.order_by(RefreshPlan.ok, RefreshPlan.item_path))]
    runs = [_run(r) for r in db.scalars(filter_column(select(RefreshRun), RefreshRun.item_path, vis)
                                        .order_by(RefreshRun.start_time.desc()).limit(300))]
    return {"plans": plans, "runs": runs}


@router.get("/refreshes/log")
def refresh_log(id: str, p: Principal = Depends(require_access), db: Session = Depends(get_db)):
    """Запуск обновления: полный текст ошибки и строки журналов PBIRS за время запуска."""
    r = db.get(RefreshRun, id)
    if r is None:
        raise HTTPException(404, "not found")
    _check_path(db, p, r.item_path)
    events = refresh_details.run_logs(db, r, include_unlinked=p.sees_everything)
    return {"run": _run(r), "lines": refresh_details.error_lines(r.details),
            "items": [logs.event_dict(e, r.item_path) for e in events],
            "agent": logs.agent_status(db), "unlinked_included": p.sees_everything}


@router.get("/subscriptions")
def subscriptions(p: Principal = Depends(require_access), db: Session = Depends(get_db)):
    q = filter_column(select(Subscription), Subscription.item_path, visible_paths(db, p))
    return {"items": [_sub(s) for s in db.scalars(q.order_by(Subscription.ok, Subscription.item_path))]}


@router.get("/alerts")
def alerts(open_only: bool = True, p: Principal = Depends(require_access), db: Session = Depends(get_db)):
    q = select(Alert)
    if open_only:
        q = q.where(Alert.resolved.is_(False))
    vis = visible_paths(db, p)
    if vis is not None:  # аналитик видит только оповещения по своим отчётам, серверные — нет
        q = filter_column(q, Alert.item_path, vis)
    return {"items": [{"id": a.id, "kind": a.kind, "severity": a.severity, "path": a.item_path, "message": a.message,
                       "first_at": _dt(a.first_at), "last_at": _dt(a.last_at), "resolved": a.resolved}
                      for a in db.scalars(q.order_by(Alert.last_at.desc()).limit(500))]}


@router.get("/server")
def server(hours: int = Query(6, ge=1, le=24 * 14), _: Principal = Depends(require_auditor),
           db: Session = Depends(get_db)):
    since = _since(hours)
    metrics: dict[str, dict[str, list]] = {}
    for m in db.scalars(select(HostMetric).where(HostMetric.ts >= since).order_by(HostMetric.ts)):
        metrics.setdefault(m.host, {}).setdefault(m.name, []).append([_dt(m.ts), m.value])
    probes = [{"target": pr.target, "ts": _dt(pr.ts), "ok": pr.ok, "latency_ms": pr.latency_ms, "error": pr.error}
              for pr in db.scalars(select(Probe).where(Probe.ts >= since).order_by(Probe.ts))]
    logs = [{"host": e.host, "ts": _dt(e.ts), "level": e.level, "source": e.source, "message": e.message}
            for e in db.scalars(select(LogEvent).where(LogEvent.ts >= since, LogEvent.level != "INFO")
                                .order_by(LogEvent.ts.desc()).limit(500))]
    return {"status": server_status(db), "metrics": metrics, "probes": probes, "logs": logs}
