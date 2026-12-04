"""API мониторинга. Все выборки по отчётам фильтруются по видимости пользователя на сервере."""
from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import case, exists, func, select
from sqlalchemy.orm import Session

from ..auth.deps import require_access, require_auditor
from ..auth.principal import Principal
from ..db import get_db
from ..models import (Alert, CatalogItem, CollectorState, Execution, HostMetric, LogEvent, Probe, RefreshPlan,
                      RefreshRun, ServiceState, Subscription, SyncRun, utcnow)
from ..monitoring.analysis import analyze, classify
from ..monitoring import logs, recommend, refresh_details
from ..pbirs import servers as srv
from ..pbirs.visibility import Visible, filter_column, in_scope, restrict, visible_paths

router = APIRouter(prefix="/api", tags=["monitoring"])
OK_STATUS = "rsSuccess"


def _dt(v):
    return v.isoformat() if v else None


def _since(hours: int):
    return utcnow() - timedelta(hours=hours)


SERVER_Q = Query("", max_length=32, description="id сервера PBIRS; пусто — все серверы")


def _vis(db: Session, p: Principal, server: str = ""):
    """Видимость пользователя, суженная до выбранного сервера."""
    return restrict(visible_paths(db, p), server)


@router.get("/overview")
def overview(hours: int = Query(24, ge=1, le=24 * 90), server: str = SERVER_Q, p: Principal = Depends(require_access),
             db: Session = Depends(get_db)):
    vis = _vis(db, p, server)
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
        result["server"] = server_status(db, server or None)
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


def _last_probes(db: Session, server: str) -> dict:
    probes = {}
    for target in ("api", "portal", "reportserver"):
        last = db.scalar(select(Probe).where(Probe.server == server, Probe.target == target)
                         .order_by(Probe.ts.desc(), Probe.id.desc()).limit(1))
        if last:
            probes[target] = {"ok": last.ok, "latency_ms": last.latency_ms, "error": last.error, "ts": _dt(last.ts)}
    return probes


def _collector_server(name: str) -> str:
    return name.split("@", 1)[1] if "@" in name else srv.DEFAULT


PBIRS_COLLECTORS = ("catalog", "executions", "refreshes", "subscriptions", "probe")


def server_status(db: Session, server: str | None = None) -> dict:
    """Проверки, службы и сборщики. server=None — все серверы (проверки подписаны именем сервера)."""
    cfgs = srv.all_configs(db)
    names = {c.id: c.name for c in cfgs}
    if server:
        probes = _last_probes(db, server)
    else:
        many = len(cfgs) > 1
        probes = {}
        for c in cfgs:
            for target, v in _last_probes(db, c.id).items():
                probes[f"{c.name} · {target}" if many else target] = v
    sq = select(ServiceState)
    if server:
        sq = sq.where(ServiceState.server == server)
    services = [{"host": s.host, "service": s.service, "status": s.status, "ts": _dt(s.ts), "server": s.server}
                for s in db.scalars(sq)]
    collectors = []
    for c in db.scalars(select(CollectorState).order_by(CollectorState.name)):
        base = c.name.split("@", 1)[0]
        sid = _collector_server(c.name)
        if server and base in PBIRS_COLLECTORS and sid != server:
            continue
        collectors.append({"name": c.name, "ok": c.ok, "last_run": _dt(c.last_run), "error": c.error,
                           "server": sid if base in PBIRS_COLLECTORS else None,
                           "server_name": names.get(sid, sid) if base in PBIRS_COLLECTORS else None})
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


def _catalog_meta(db: Session, server: str = "") -> dict:
    runs = db.scalars(select(SyncRun).where(SyncRun.kind == "catalog", SyncRun.ok.is_(True))
                      .order_by(SyncRun.id.desc()).limit(50)).all()
    last = next((r for r in runs if not server or (r.stats or {}).get("server", srv.DEFAULT) == server), None)
    states = [st for st in db.scalars(select(CollectorState).where(CollectorState.name.startswith("catalog")))
              if st.name.split("@", 1)[0] == "catalog" and (not server or _collector_server(st.name) == server)]
    names = srv.names(db)
    errors = [(f"{names.get(_collector_server(st.name), _collector_server(st.name))}: " if len(states) > 1 else "")
              + st.error for st in states if not st.ok]
    q = select(func.count()).select_from(CatalogItem)
    if server:
        q = q.where(CatalogItem.server == server)
    return {"items": db.scalar(q) or 0,
            "synced_at": _dt(last.finished_at) if last else None,
            "source": (last.stats or {}).get("source", "sql") if last else None,
            "error": "; ".join(errors)}


@router.get("/reports")
def reports(days: int = Query(7, ge=1, le=366), date_from: date | None = None, date_to: date | None = None,
            q: str = "", type: str = "", folder: str = "", errors_only: bool = False,
            slow_ms: int = Query(0, ge=0), min_views: int = Query(0, ge=0), used: str = Query("", pattern="^(|used|unused)$"),
            server: str = SERVER_Q, p: Principal = Depends(require_access), db: Session = Depends(get_db)):
    vis = _vis(db, p, server)
    since, until = _period(days, date_from, date_to)
    names = srv.names(db)
    items_q = filter_column(select(CatalogItem).where(CatalogItem.type.notin_(["Folder", "DataSource"])),
                            CatalogItem.path, vis)
    items = {(it.server, it.path): it for it in db.scalars(items_q.order_by(CatalogItem.path).limit(20000))}
    in_period = (Execution.time_start >= since) & (Execution.time_start < until)
    ok_dur = case((Execution.status == OK_STATUS, Execution.duration_ms), else_=None)
    stats = {(r[0], r[1]): r[2:] for r in db.execute(filter_column(select(
        Execution.server, Execution.item_path,
        func.count(func.distinct(Execution.execution_id)),
        func.count(func.distinct(Execution.user_name)),
        func.avg(ok_dur), func.min(ok_dur), func.max(ok_dur),
        func.count(func.distinct(case((Execution.status != OK_STATUS, Execution.execution_id), else_=None))),
        func.max(Execution.time_start),
    ).where(in_period).group_by(Execution.server, Execution.item_path), Execution.item_path, vis)).all()}
    top_err: dict[tuple[str, str], tuple[str, int]] = {}
    for sid, path, status, n in db.execute(filter_column(
            select(Execution.server, Execution.item_path, Execution.status, func.count())
            .where(in_period, Execution.status != OK_STATUS)
            .group_by(Execution.server, Execution.item_path, Execution.status), Execution.item_path, vis)).all():
        if n > top_err.get((sid, path), ("", 0))[1]:
            top_err[(sid, path)] = (status, n)
    plans = {(pl.server, pl.item_path): pl
             for pl in db.scalars(filter_column(select(RefreshPlan), RefreshPlan.item_path, vis))}
    recs: dict[tuple[str, str], list[dict]] = {}
    for r in recommend.build(db, vis, since, until)["recommendations"]:
        recs.setdefault((r["server"], r["path"]), []).append(r)
    out = []
    # отчёты из журнала тоже показываем, если каталог не загружен
    for key in sorted(set(items) | set(stats), key=lambda k: (k[1], k[0])):
        sid, path = key
        it = items.get(key)
        st = stats.get(key, (0, 0, None, None, None, 0, None))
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
        pl = plans.get(key)
        te = top_err.get(key)
        out.append({
            "server": sid, "server_name": names.get(sid, sid), "path": path, "name": it.name if it else path.rsplit("/", 1)[-1], "type": typ,
            "in_catalog": it is not None, "modified_at": _dt(it.modified_at) if it else None,
            "views": views, "users": st[1], "avg_ms": int(st[2] or 0), "min_ms": int(st[3] or 0),
            "max_ms": int(st[4] or 0), "errors": int(errs or 0),
            "error_rate": round(errs / views * 100, 1) if views else 0.0,
            "top_error": {**classify(te[0]), "count": te[1]} if te else None, "last_view": _dt(st[6]),
            "refresh": {"ok": pl.ok, "last_run": _dt(pl.last_run), "status": pl.last_status} if pl else None,
            "issues": [{"priority": r["priority"], "kind": r["kind"], "title": r["title"]} for r in recs.get(key, [])
                       if r["priority"] != "info"],
        })
    return {"days": days, "from": _dt(since), "to": _dt(until - timedelta(seconds=1)), "items": out[:3000], "total": len(out),
            "catalog": _catalog_meta(db, server)}


def _check_path(db: Session, p: Principal, path: str, server: str = srv.DEFAULT) -> None:
    vis = visible_paths(db, p)
    if vis is not None and not vis.allows(server or srv.DEFAULT, path):
        raise HTTPException(404, "not found")


@router.get("/reports/detail")
def report_detail(path: str, days: int = Query(30, ge=1, le=366), date_from: date | None = None,
                  date_to: date | None = None, server: str = srv.DEFAULT, p: Principal = Depends(require_access),
                  db: Session = Depends(get_db)):
    server = server or srv.DEFAULT
    _check_path(db, p, path, server)
    since, until = _period(days, date_from, date_to)
    item = db.scalar(select(CatalogItem).where(CatalogItem.server == server, CatalogItem.path == path))
    period = (Execution.server == server, Execution.item_path == path, Execution.time_start >= since,
              Execution.time_start < until)
    rows = [_exec(e) for e in db.scalars(select(Execution).where(*period)
                                         .order_by(Execution.time_start.desc()).limit(50000))]
    analytics = analyze(rows)
    diag = diagnosis(db, p, path, rows, since, until, server)
    recs = recommend.build(db, Visible.of(server, path), since, until)  # доступ к отчёту уже проверен
    users = db.execute(select(Execution.user_name, func.count(func.distinct(Execution.execution_id)),
                              func.max(Execution.time_start),
                              func.count(func.distinct(case((Execution.status != OK_STATUS, Execution.execution_id),
                                                            else_=None))))
                       .where(*period)
                       .group_by(Execution.user_name).order_by(func.count(func.distinct(Execution.execution_id)).desc())
                       .limit(200)).all()
    return {
        "item": {"path": path, "name": item.name if item else path.rsplit("/", 1)[-1],
                 "type": item.type if item else "", "server": server,
                 "server_name": srv.names(db).get(server, server)},
        "from": _dt(since), "to": _dt(until - timedelta(seconds=1)),
        "analytics": analytics,
        "diagnosis": diag,
        "recommendations": recs["recommendations"],
        "executions": rows[:500],
        "error_executions": [r for r in rows if r["status"] != OK_STATUS][:200],
        "users": [{"user": u, "views": n, "last": _dt(t), "errors": e} for u, n, t, e in users],
        "refreshes": [_run(r) for r in db.scalars(select(RefreshRun).where(RefreshRun.server == server,
                                                                           RefreshRun.item_path == path)
                                                  .order_by(RefreshRun.start_time.desc()).limit(100))],
        "subscriptions": [_sub(s) for s in db.scalars(select(Subscription).where(Subscription.server == server,
                                                                                 Subscription.item_path == path))],
    }


def diagnosis(db: Session, p: Principal, path: str, rows: list[dict], since, until,
              server: str = srv.DEFAULT) -> dict:
    """Анализ журналов PBIRS по отчёту и сообщений неудачных обновлений данных."""
    msgs = failed_refresh_texts(db, path, since, until, server=server)
    times = [datetime.fromisoformat(r["start"]) for r in rows if r["status"] != OK_STATUS and r["start"]]
    # записи, где отчёт назван явно, видят все, у кого есть доступ к отчёту; ошибки сервера рядом по времени
    # без упоминания отчёта — только администраторы и аудиторы (там могут быть чужие отчёты)
    events = logs.report_logs(db, path, since, until, times, include_unlinked=p.sees_everything, server=server)
    res = logs.analyze(events, path, logs.agent_status(db, server), list(msgs))
    res["recent"] = [logs.event_dict(e, path) for e in events[:20]]
    return res


def failed_refresh_texts(db: Session, path: str, since, until, limit: int = 200,
                         server: str = srv.DEFAULT) -> list[str]:
    """Тексты упавших обновлений отчёта за период: сообщение и полный текст ошибки (первая ошибка — первой,
    чтобы разбор причин опирался на первопричину, а не на «команда отменена»)."""
    out = []
    for r in db.scalars(select(RefreshRun).where(RefreshRun.server == server, RefreshRun.item_path == path,
                                                 RefreshRun.ok.is_(False),
                                                 RefreshRun.start_time >= since, RefreshRun.start_time < until)
                        .order_by(RefreshRun.start_time.desc()).limit(limit)):
        root = refresh_details.root_error(r.details)
        out.append("\n".join(x for x in (root, r.message, r.details) if x))
    return out


def _exec(e: Execution) -> dict:
    return {"execution_id": e.execution_id, "user": e.user_name, "action": e.item_action, "start": _dt(e.time_start),
            "duration_ms": e.duration_ms, "data_ms": e.time_data_ms, "processing_ms": e.time_processing_ms,
            "rendering_ms": e.time_rendering_ms, "status": e.status, "format": e.format, "source": e.source,
            "rows": e.row_count, "path": e.item_path, "server": e.server}


def _run(r: RefreshRun) -> dict:
    return {"id": r.id, "server": r.server, "path": r.item_path, "start": _dt(r.start_time), "end": _dt(r.end_time),
            "status": r.status, "ok": r.ok, "message": r.message, "details": r.details,
            "session_id": refresh_details.session_id(r.details), "error": refresh_details.root_error(r.details),
            "owner": r.owner, "cause": None if r.ok else refresh_details.diagnose_run(r.message, r.details)}


def _sub(s: Subscription) -> dict:
    return {"id": s.id, "server": s.server, "path": s.item_path, "description": s.description, "owner": s.owner, "delivery": s.delivery,
            "schedule": s.schedule, "active": s.active, "last_run": _dt(s.last_run), "last_status": s.last_status,
            "ok": s.ok}


@router.get("/usage")
def usage(days: int = Query(30, ge=1, le=180), server: str = SERVER_Q, p: Principal = Depends(require_access),
          db: Session = Depends(get_db)):
    """Кто что открывает: топ пользователей и отчётов."""
    vis = _vis(db, p, server)
    since = _since(days * 24)
    views = func.count(func.distinct(Execution.execution_id))
    top_users = db.execute(filter_column(select(Execution.user_name, views, func.count(func.distinct(Execution.item_path)))
                                         .where(Execution.time_start >= since), Execution.item_path, vis)
                           .group_by(Execution.user_name).order_by(views.desc()).limit(50)).all()
    top_reports = db.execute(filter_column(select(Execution.server, Execution.item_path, views,
                                                  func.count(func.distinct(Execution.user_name)))
                                           .where(Execution.time_start >= since), Execution.item_path, vis)
                             .group_by(Execution.server, Execution.item_path).order_by(views.desc()).limit(50)).all()
    unused_q = filter_column(select(CatalogItem.server, CatalogItem.path, CatalogItem.type).where(
        CatalogItem.type.in_(["Report", "PowerBIReport", "MobileReport"]),
        ~exists().where(Execution.server == CatalogItem.server, Execution.item_path == CatalogItem.path,
                        Execution.time_start >= since)),
        CatalogItem.path, vis)
    names = srv.names(db)
    return {
        "days": days,
        "top_users": [{"user": u, "views": v, "reports": r} for u, v, r in top_users],
        "top_reports": [{"server": sid, "server_name": names.get(sid, sid), "path": pth, "views": v, "users": u}
                        for sid, pth, v, u in top_reports],
        "unused": [{"server": sid, "server_name": names.get(sid, sid), "path": pth, "type": t}
                   for sid, pth, t in db.execute(unused_q.order_by(CatalogItem.path).limit(500))],
    }


@router.get("/refreshes")
def refreshes(failed_only: bool = False, server: str = SERVER_Q, p: Principal = Depends(require_access),
              db: Session = Depends(get_db)):
    vis = _vis(db, p, server)
    q = filter_column(select(RefreshPlan), RefreshPlan.item_path, vis)
    if failed_only:
        q = q.where(RefreshPlan.ok.is_(False))
    plans = [{"id": pl.id, "server": pl.server, "path": pl.item_path, "description": pl.description, "owner": pl.owner,
              "schedule": pl.schedule, "last_run": _dt(pl.last_run), "last_status": pl.last_status, "ok": pl.ok}
             for pl in db.scalars(q.order_by(RefreshPlan.ok, RefreshPlan.item_path))]
    runs = [_run(r) for r in db.scalars(filter_column(select(RefreshRun), RefreshRun.item_path, vis)
                                        .order_by(RefreshRun.start_time.desc()).limit(300))]
    return {"plans": plans, "runs": runs}


@router.get("/refreshes/log")
def refresh_log(id: str, server: str = srv.DEFAULT, p: Principal = Depends(require_access),
                db: Session = Depends(get_db)):
    """Запуск обновления: полный текст ошибки и строки журналов PBIRS за время запуска."""
    r = db.get(RefreshRun, (server or srv.DEFAULT, id))
    if r is None:
        raise HTTPException(404, "not found")
    _check_path(db, p, r.item_path, r.server)
    events = refresh_details.run_logs(db, r, include_unlinked=p.sees_everything)
    return {"run": _run(r), "lines": refresh_details.error_lines(r.details),
            "items": [logs.event_dict(e, r.item_path) for e in events],
            "agent": logs.agent_status(db, r.server), "unlinked_included": p.sees_everything}


@router.get("/subscriptions")
def subscriptions(server: str = SERVER_Q, p: Principal = Depends(require_access), db: Session = Depends(get_db)):
    q = filter_column(select(Subscription), Subscription.item_path, _vis(db, p, server))
    return {"items": [_sub(s) for s in db.scalars(q.order_by(Subscription.ok, Subscription.item_path))]}


@router.get("/alerts")
def alerts(open_only: bool = True, server: str = SERVER_Q, p: Principal = Depends(require_access),
           db: Session = Depends(get_db)):
    q = select(Alert)
    if open_only:
        q = q.where(Alert.resolved.is_(False))
    vis = _vis(db, p, server)
    if vis is not None:  # аналитик видит только оповещения по своим отчётам, серверные — нет
        q = filter_column(q, Alert.item_path, vis)
    return {"items": [{"id": a.id, "kind": a.kind, "severity": a.severity, "server": a.server, "path": a.item_path,
                       "message": a.message,
                       "first_at": _dt(a.first_at), "last_at": _dt(a.last_at), "resolved": a.resolved}
                      for a in db.scalars(q.order_by(Alert.last_at.desc()).limit(500))]}


@router.get("/server")
def server(hours: int = Query(6, ge=1, le=24 * 14), server: str = SERVER_Q, _: Principal = Depends(require_auditor),
           db: Session = Depends(get_db)):
    since = _since(hours)
    names = srv.names(db)
    mq = select(HostMetric).where(HostMetric.ts >= since)
    pq = select(Probe).where(Probe.ts >= since)
    lq = select(LogEvent).where(LogEvent.ts >= since, LogEvent.level != "INFO")
    if server:
        mq, pq, lq = (mq.where(HostMetric.server == server), pq.where(Probe.server == server),
                      lq.where(LogEvent.server == server))
    metrics: dict[str, dict[str, list]] = {}
    for m in db.scalars(mq.order_by(HostMetric.ts)):
        metrics.setdefault(m.host, {}).setdefault(m.name, []).append([_dt(m.ts), m.value])
    probes = [{"server": pr.server, "server_name": names.get(pr.server, pr.server), "target": pr.target,
               "ts": _dt(pr.ts), "ok": pr.ok, "latency_ms": pr.latency_ms, "error": pr.error}
              for pr in db.scalars(pq.order_by(Probe.ts))]
    logs = [{"server": e.server, "host": e.host, "ts": _dt(e.ts), "level": e.level, "source": e.source,
             "message": e.message}
            for e in db.scalars(lq.order_by(LogEvent.ts.desc()).limit(500))]
    return {"status": server_status(db, server or None), "metrics": metrics, "probes": probes, "logs": logs}


# ------------------------------------------------------------------ все серверы вместе
@router.get("/servers")
def servers_overview(hours: int = Query(24, ge=1, le=24 * 30), p: Principal = Depends(require_access),
                     db: Session = Depends(get_db)):
    """Сводка по каждому серверу PBIRS: просмотры, ошибки, обновления, оповещения; для аудиторов — доступность,
    агент и сборщики. Аналитик видит цифры только по своим отчётам и не видит адресов серверов."""
    since = _since(hours)
    vis = visible_paths(db, p)
    cfgs = srv.all_configs(db)
    known = {c.id for c in cfgs}
    # данные остаются и у сервера, которого уже нет в списке, — показываем его, пока данные не удалены
    for (sid,) in db.execute(select(Execution.server).distinct()).all():
        if sid not in known:
            cfgs.append(srv.ServerConfig(id=sid, name=sid, url="", enabled=False))
            known.add(sid)
    ex = {r[0]: r[1:] for r in db.execute(filter_column(select(
        Execution.server, func.count(func.distinct(Execution.execution_id)),
        func.count(func.distinct(Execution.user_name)),
        func.count(func.distinct(case((Execution.status != OK_STATUS, Execution.execution_id), else_=None))),
        func.avg(case((Execution.status == OK_STATUS, Execution.duration_ms), else_=None)),
    ).where(Execution.time_start >= since).group_by(Execution.server), Execution.item_path, vis)).all()}
    reports = dict(db.execute(filter_column(select(CatalogItem.server, func.count()).where(
        CatalogItem.type.in_(REPORT_TYPES)).group_by(CatalogItem.server), CatalogItem.path, vis)).all())
    ref_bad = dict(db.execute(filter_column(select(RefreshPlan.server, func.count()).where(
        RefreshPlan.ok.is_(False)).group_by(RefreshPlan.server), RefreshPlan.item_path, vis)).all())
    sub_bad = dict(db.execute(filter_column(select(Subscription.server, func.count()).where(
        Subscription.ok.is_(False), Subscription.active.is_(True)).group_by(Subscription.server),
        Subscription.item_path, vis)).all())
    aq = select(Alert.server, func.count()).where(Alert.resolved.is_(False))
    if vis is not None:
        aq = filter_column(aq, Alert.item_path, vis)
    alerts_open = dict(db.execute(aq.group_by(Alert.server)).all())
    crit = dict(db.execute(select(Alert.server, func.count()).where(
        Alert.resolved.is_(False), Alert.severity == "critical", Alert.item_path == "").group_by(Alert.server)).all())
    items = []
    for c in cfgs:
        views, users, errors, avg = ex.get(c.id, (0, 0, 0, None))
        row = {"id": c.id, "name": c.name, "default": c.is_default, "enabled": c.enabled,
               "reports": reports.get(c.id, 0), "views": views or 0, "users": users or 0, "errors": int(errors or 0),
               "error_rate": round((errors or 0) / views * 100, 1) if views else 0.0, "avg_ms": int(avg or 0),
               "refresh_failed": ref_bad.get(c.id, 0), "subscriptions_failed": sub_bad.get(c.id, 0),
               "open_alerts": alerts_open.get(c.id, 0)}
        if p.is_auditor:
            row.update(_server_health(db, c, since))
            row["critical_alerts"] = crit.get(c.id, 0)
            row["status"] = _verdict(row)
        else:
            row["status"] = "bad" if row["refresh_failed"] or _many_errors(row) else \
                ("warn" if row["subscriptions_failed"] or row["error_rate"] >= 5 else "ok")
        items.append(row)
    return {"hours": hours, "items": items, "multi": len(items) > 1}


def _server_health(db: Session, c: srv.ServerConfig, since) -> dict:
    total, ok, avg_ms = db.execute(select(func.count(), func.sum(case((Probe.ok.is_(True), 1), else_=0)),
                                          func.avg(Probe.latency_ms))
                                   .where(Probe.server == c.id, Probe.target == "api", Probe.ts >= since)).one()
    hosts = []
    for host, last in db.execute(select(HostMetric.host, func.max(HostMetric.ts)).where(HostMetric.server == c.id)
                                 .group_by(HostMetric.host)).all():
        last = last if last.tzinfo else last.replace(tzinfo=timezone.utc)
        latest = {}
        for name in ("cpu_percent", "memory_used_percent"):
            v = db.scalar(select(HostMetric.value).where(HostMetric.server == c.id, HostMetric.host == host,
                                                         HostMetric.name == name)
                          .order_by(HostMetric.ts.desc()).limit(1))
            if v is not None:
                latest[name] = round(v, 1)
        hosts.append({"host": host, "last_seen": _dt(last), "online": utcnow() - last < timedelta(minutes=15),
                      **latest})
    services_down = db.scalar(select(func.count()).select_from(ServiceState).where(
        ServiceState.server == c.id, func.lower(ServiceState.status) != "running")) or 0
    failing = [st.name.split("@", 1)[0] for st in db.scalars(select(CollectorState))
               if st.name.split("@", 1)[0] in PBIRS_COLLECTORS and _collector_server(st.name) == c.id and not st.ok]
    return {"url": c.url, "auth": c.auth, "probes": _last_probes(db, c.id),
            "availability": round((ok or 0) / total * 100, 1) if total else None,
            "latency_ms": int(avg_ms or 0), "agents": hosts, "services_down": services_down,
            "collectors_failing": failing}


def _many_errors(row: dict) -> bool:
    """Много ошибок у пользователей: не меньше 10% просмотров и не меньше 5 штук (2 из 20 — ещё не авария)."""
    return row["error_rate"] >= 10 and row["errors"] >= 5


def _verdict(row: dict) -> str:
    """ok | warn | bad | off | unknown — цвет карточки сервера."""
    if not row["enabled"] and not row["probes"]:
        return "off"
    api = row["probes"].get("api")
    if api is not None and not api["ok"]:
        return "bad"
    if row["services_down"] or row["critical_alerts"] or row["refresh_failed"] or _many_errors(row):
        return "bad"
    if row["collectors_failing"] or row["subscriptions_failed"] or any(not h["online"] for h in row["agents"]) \
            or row["error_rate"] >= 5 or (row["availability"] is not None and row["availability"] < 99):
        return "warn"
    if not row["probes"] and not row["views"]:
        return "unknown"
    return "ok"
