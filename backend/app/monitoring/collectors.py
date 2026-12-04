"""Сборщики данных PBIRS. Каждый получает источник параметром, чтобы его можно было подменить в тестах."""
from __future__ import annotations

import logging
import statistics
from collections.abc import Callable
from datetime import datetime, timedelta, timezone

import httpx
from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from ..config import get_settings
from ..models import (Alert, CatalogAcl, CatalogItem, CollectorState, Execution, HostMetric, LogEvent, Probe,
                      RefreshPlan, RefreshRun, Subscription, SyncRun, utcnow)
from ..pbirs import catalogdb, servers
from ..pbirs.rest import PbirsClient
from ..pbirs.servers import DEFAULT, ServerConfig
from ..redis_client import get_redis
from .alerts import raise_alert, resolve_alert
from .refresh_details import fill_from_catalog, history_details, needs_details

log = logging.getLogger(__name__)
FAIL_WORDS = ("error", "fail", "exception", "ошибк", "сбой", "не удалось")


def is_failure(status: str | None) -> bool:
    t = (status or "").lower()
    return any(w in t for w in FAIL_WORDS)


def parse_dt(v) -> datetime | None:
    if v is None or v == "":
        return None
    if isinstance(v, datetime):
        return v if v.tzinfo else v.replace(tzinfo=timezone.utc)
    s = str(v).replace("Z", "+00:00")
    if "." in s:  # .NET отдаёт 7 знаков долей секунды
        head, _, tail = s.partition(".")
        frac = "".join(ch for ch in tail if ch.isdigit())
        rest = tail[len(frac):]
        s = f"{head}.{frac[:6]}{rest}"
    dt = datetime.fromisoformat(s)
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _state(db: Session, name: str) -> CollectorState:
    st = db.get(CollectorState, name)
    if st is None:
        st = CollectorState(name=name)
        db.add(st)
    return st


def run_collector(db: Session, name: str, fn: Callable[[], dict]) -> dict:
    st = _state(db, name)
    try:
        result = fn()
        st.ok, st.error = True, (result.get("warning") or "")[:2000] if isinstance(result, dict) else ""
        return result
    except Exception as e:  # noqa: BLE001
        db.rollback()
        st = _state(db, name)
        raw = f"{type(e).__name__}: {e}"
        hint = catalogdb.explain(e)
        st.ok, st.error = False, (raw if hint == str(e)[:500] else f"{hint}. {raw}")[:2000]
        log.exception("collector %s failed", name)
        return {"error": st.error}
    finally:
        st.last_run = utcnow()
        db.commit()


# ------------------------------------------------------------------ каталог и права
REST_TYPES = {"DataSet": "Dataset"}
REST_SKIP_TYPES = {"Component", "Resource"}


def catalog_from_rest(client: PbirsClient) -> list[dict]:
    """Каталог и права через REST API PBIRS — запасной путь, когда база ReportServer недоступна.
    Права берутся из CatalogItems(id)/Policies (для наследующих элементов сервер отдаёт права родителя)."""
    rows: list[dict] = []
    folder_acl: dict[str, list[tuple[str, str]]] = {}
    items = [it for it in client.get_all("CatalogItems") if it.get("Type") not in REST_SKIP_TYPES and it.get("Path")]
    items.sort(key=lambda it: it["Path"].count("/"))  # папки раньше вложенных элементов

    def policies(it) -> list[tuple[str, str]]:
        try:
            pol = client.api(f"CatalogItems({it['Id']})/Policies")
        except httpx.HTTPStatusError as e:
            if e.response.status_code in (403, 404):
                return []
            raise
        if pol.get("InheritParentPolicy") and not pol.get("Policies"):
            return folder_acl.get(it["Path"].rsplit("/", 1)[0] or "/", [])
        return [(x.get("GroupUserName") or "", r.get("Name") or "") for x in pol.get("Policies") or []
                for r in x.get("Roles") or []]

    for it in items:
        acl = policies(it)
        if it.get("Type") == "Folder":
            folder_acl[it["Path"]] = acl
        typ = REST_TYPES.get(it.get("Type"), it.get("Type") or "")
        for user, role in acl or [("", "")]:
            rows.append({"ItemID": it["Id"], "Path": it["Path"], "Name": it.get("Name") or "", "Type": typ,
                         "ModifiedDate": it.get("ModifiedDate"), "UserName": user, "RoleName": role})
    return rows


def _sid(cfg: ServerConfig | None) -> str:
    return cfg.id if cfg is not None else DEFAULT


def sync_catalog_auto(db: Session, client_factory: Callable[[], PbirsClient] | None = None,
                      server: ServerConfig | None = None) -> dict:
    """Каталог из базы ReportServer; если SQL недоступен — через REST API (без журнала выполнений)."""
    try:
        rows = catalogdb.items_with_acl(server.sql_dsn) if server and not server.is_default \
            else catalogdb.items_with_acl()
    except Exception as e:  # noqa: BLE001
        sql_error = catalogdb.explain(e)
        log.warning("catalog via SQL failed, falling back to REST: %s", e)
    else:
        return sync_catalog(db, rows, server=_sid(server))
    client = (client_factory or (lambda: PbirsClient(server=server)))()
    try:
        stats = sync_catalog(db, catalog_from_rest(client), source="rest", server=_sid(server))
    finally:
        client.close()
    return {**stats, "warning": f"Каталог загружен через REST API: база ReportServer недоступна ({sql_error})"}


def _item_type(v) -> str:
    if isinstance(v, int) or str(v).isdigit():
        return catalogdb.ITEM_TYPES.get(int(v), str(v))
    return str(v)


def sync_catalog(db: Session, rows: list[dict] | None = None, source: str = "sql", server: str = DEFAULT) -> dict:
    rows = catalogdb.items_with_acl() if rows is None else rows
    run = SyncRun(kind="catalog")
    db.add(run)
    items: dict[str, CatalogItem] = {}
    acl: set[tuple[str, str, str]] = set()
    now = utcnow()
    for r in rows:
        iid = str(r["ItemID"]).lower()
        if iid not in items:
            items[iid] = CatalogItem(server=server, item_id=iid, path=r["Path"], name=r["Name"],
                                     type=_item_type(r["Type"]),
                                     modified_at=parse_dt(r.get("ModifiedDate")), synced_at=now)
        if r.get("UserName"):
            acl.add((iid, str(r["UserName"]).lower(), str(r["RoleName"])))
    db.execute(delete(CatalogAcl).where(CatalogAcl.server == server))
    db.execute(delete(CatalogItem).where(CatalogItem.server == server))
    db.add_all(items.values())
    db.add_all(CatalogAcl(server=server, item_id=i, principal=p, role=ro) for i, p, ro in acl)
    stats = {"items": len(items), "acl": len(acl), "source": source, "server": server}
    run.ok, run.stats, run.finished_at = True, stats, utcnow()
    db.commit()
    for k in get_redis().scan_iter("vis:*"):  # права поменялись — сбросить кэш видимости
        get_redis().delete(k)
    return stats


# ------------------------------------------------------------------ выполнения (ExecutionLog3)
def collect_executions(db: Session, fetch: Callable[[datetime], list[dict]] | None = None,
                       server: ServerConfig | None = None) -> dict:
    sid = _sid(server)
    if fetch is None:
        dsn = server.sql_dsn if server else None
        fetch = lambda since: catalogdb.executions_since(since, dsn=dsn)  # noqa: E731
    st = _state(db, servers.collector_name("executions", sid))
    since = parse_dt(st.cursor) or (utcnow() - timedelta(days=7))
    rows = fetch(since)
    seen = set(db.execute(select(Execution.execution_id, Execution.item_action).where(
        Execution.server == sid, Execution.time_start >= since)).all())
    added = 0
    last = since
    for r in rows:
        start = parse_dt(r["TimeStart"])
        key = (str(r["ExecutionId"]), str(r.get("ItemAction") or ""))
        if key in seen:
            continue
        seen.add(key)
        end = parse_dt(r.get("TimeEnd"))
        db.add(Execution(
            server=sid, execution_id=key[0], item_path=r.get("ItemPath") or "", user_name=r.get("UserName") or "",
            item_action=key[1], time_start=start, time_end=end,
            duration_ms=int((end - start).total_seconds() * 1000) if end and start else 0,
            time_data_ms=int(r.get("TimeDataRetrieval") or 0), time_processing_ms=int(r.get("TimeProcessing") or 0),
            time_rendering_ms=int(r.get("TimeRendering") or 0), source=r.get("Source") or "",
            status=r.get("Status") or "", format=r.get("Format") or "", byte_count=int(r.get("ByteCount") or 0),
            row_count=int(r.get("RowCount") or 0),
        ))
        added += 1
        if start and start > last:
            last = start
    # курсор чуть назад: строки с той же секундой, записанные позже, не потеряются (дубли отсекаются выше)
    st.cursor = (last - timedelta(seconds=1)).isoformat() if added else st.cursor
    db.commit()
    return {"added": added}


# ------------------------------------------------------------------ обновления данных и подписки
def refresh_plans(client: PbirsClient) -> list[dict]:
    """Планы обновления. Часть сборок PBIRS отвечает 405 на GET всей коллекции CacheRefreshPlans —
    тогда собираем планы по каждому Power BI-отчёту (PowerBIReports(id)/CacheRefreshPlans)."""
    try:
        return client.get_all("CacheRefreshPlans")
    except httpx.HTTPStatusError as e:
        if e.response.status_code not in (400, 404, 405, 501):
            raise
    plans: list[dict] = []
    for rep in client.get_all("PowerBIReports"):
        try:
            chunk = client.api(f"PowerBIReports({rep['Id']})/CacheRefreshPlans").get("value", [])
        except httpx.HTTPStatusError as e:
            if e.response.status_code in (403, 404):
                continue
            raise
        for p in chunk:
            if not p.get("CatalogItemPath"):
                p["CatalogItemPath"] = rep.get("Path") or ""
        plans.extend(chunk)
    return plans


def collect_refreshes(db: Session, client: PbirsClient) -> dict:
    cfg = getattr(client, "server", None)
    sid = _sid(cfg)
    plans = refresh_plans(client)
    new_runs = 0
    for p in plans:
        pid = str(p["Id"]).lower()
        path = p.get("CatalogItemPath") or ""
        last_run = parse_dt(p.get("LastRunTime"))
        rec = db.get(RefreshPlan, (sid, pid))
        changed = rec is None or (last_run and (rec.last_run is None or last_run > parse_dt(rec.last_run)))
        rec = rec or RefreshPlan(server=sid, id=pid)
        rec.item_path, rec.description, rec.owner = path, p.get("Description") or "", p.get("Owner") or ""
        rec.schedule = p.get("ScheduleDescription") or ""
        rec.last_run, rec.last_status = last_run, p.get("LastStatus") or ""
        rec.ok = not is_failure(rec.last_status)
        db.merge(rec)
        if changed or needs_details(db, pid, rec.ok, sid):
            for h in client.api(f"CacheRefreshPlans({pid})/History").get("value", []):
                hid = f"{pid}:{h.get('SubscriptionHistoryId', h.get('Id'))}"
                details = history_details(h)
                if (known := db.get(RefreshRun, (sid, hid))) is not None:
                    if details and not known.details:
                        known.details = details
                    continue
                status = h.get("Status") or ""
                ok = not is_failure(status) and not is_failure(h.get("Message"))
                db.add(RefreshRun(server=sid, id=hid, plan_id=pid, item_path=h.get("CatalogItemPath") or path,
                                  owner=h.get("Owner") or rec.owner, start_time=parse_dt(h.get("StartTime")),
                                  end_time=parse_dt(h.get("EndTime")), status=status, ok=ok,
                                  message=(h.get("Message") or "")[:4000], details=details))
                new_runs += 1
        key = servers.alert_key(sid, f"refresh:{pid}")
        if rec.ok:
            resolve_alert(db, key)
        else:
            raise_alert(db, key, "refresh_failed", "warning",
                        f"Обновление данных не выполнено: {path}. {rec.last_status}"[:2000], item_path=path, server=sid)
    db.commit()
    filled = fill_from_catalog(db, server=sid, dsn=(cfg.sql_dsn or None) if cfg is not None and not cfg.is_default
                               else None).get("filled", 0)
    return {"plans": len(plans), "new_runs": new_runs, **({"details_filled": filled} if filled else {})}


def collect_subscriptions(db: Session, client: PbirsClient) -> dict:
    srv = _sid(getattr(client, "server", None))
    subs = client.get_all("Subscriptions")
    failed = 0
    for s in subs:
        sub_id = str(s["Id"]).lower()
        rec = db.get(Subscription, (srv, sub_id)) or Subscription(server=srv, id=sub_id)
        rec.item_path = s.get("Report") or ""
        rec.description, rec.owner = s.get("Description") or "", s.get("Owner") or ""
        rec.delivery = s.get("DeliveryExtension") or ""
        rec.schedule = s.get("ScheduleDescription") or ""
        rec.active = bool(s.get("IsActive", True))
        rec.last_run, rec.last_status = parse_dt(s.get("LastRunTime")), s.get("LastStatus") or ""
        rec.ok = not is_failure(rec.last_status)
        db.merge(rec)
        key = servers.alert_key(srv, f"subscription:{sub_id}")
        if rec.ok or not rec.active:
            resolve_alert(db, key)
        else:
            failed += 1
            raise_alert(db, key, "subscription_failed", "warning",
                        f"Подписка «{rec.description}» не доставлена: {rec.last_status}"[:2000], item_path=rec.item_path,
                        server=srv)
    db.commit()
    return {"subscriptions": len(subs), "failed": failed}


# ------------------------------------------------------------------ доступность
def probe_all(db: Session, client: PbirsClient) -> dict:
    cfg = getattr(client, "server", None)
    sid = _sid(cfg)
    out = {}
    for target in ("api", "portal", "reportserver"):
        ok, ms, err = client.probe(target)
        db.add(Probe(server=sid, target=target, ok=ok, latency_ms=ms, error=err))
        out[target] = ok
    db.commit()
    for target in out:
        last3 = db.scalars(select(Probe.ok).where(Probe.server == sid, Probe.target == target)
                           .order_by(Probe.ts.desc(), Probe.id.desc()).limit(3)).all()
        key = servers.alert_key(sid, f"probe:{target}")
        if len(last3) == 3 and not any(last3):
            name = cfg.name if cfg is not None and not cfg.is_default else "PBIRS"
            raise_alert(db, key, "server_unavailable", "critical", f"{name} недоступен ({target}): 3 проверки подряд",
                        server=sid)
        elif last3 and last3[0]:
            resolve_alert(db, key)
    return out


# ------------------------------------------------------------------ правила по накопленным данным
def evaluate_rules(db: Session) -> dict:
    s = get_settings()
    now = utcnow()
    fired = 0
    # медленные отчёты: p95 длительности за последний час
    rows = db.execute(select(Execution.server, Execution.item_path, Execution.duration_ms)
                      .where(Execution.time_start >= now - timedelta(hours=1))).all()
    by_item: dict[tuple[str, str], list[int]] = {}
    for sid, path, ms in rows:
        by_item.setdefault((sid, path), []).append(ms)
    for (sid, path), values in by_item.items():
        if len(values) < 5:
            continue
        p95 = statistics.quantiles(values, n=20)[18] / 1000
        key = servers.alert_key(sid, f"slow:{path}")
        if p95 > s.alert_slow_report_p95_seconds:
            raise_alert(db, key, "slow_report", "warning", f"Медленный отчёт {path}: p95 {p95:.1f} с за час",
                        item_path=path, server=sid)
            fired += 1
        else:
            resolve_alert(db, key)
    # агент молчит
    hosts = db.execute(select(HostMetric.host, func.max(HostMetric.ts), func.max(HostMetric.server))
                       .group_by(HostMetric.host)).all()
    for host, last, sid in hosts:
        last = last if last.tzinfo else last.replace(tzinfo=timezone.utc)
        key = f"agent:{host}"
        if now - last > timedelta(minutes=s.alert_agent_silence_minutes):
            raise_alert(db, key, "agent_silent", "critical", f"Агент на {host} не присылает данные с {last:%H:%M} UTC",
                        server=sid or DEFAULT)
            fired += 1
        else:
            resolve_alert(db, key)
    # CPU выше порога 5 минут подряд
    for host, sid in db.execute(select(HostMetric.host, func.max(HostMetric.server)).group_by(HostMetric.host)).all():
        cpu = db.scalars(select(HostMetric.value).where(
            HostMetric.host == host, HostMetric.name == "cpu_percent",
            HostMetric.ts >= now - timedelta(minutes=5))).all()
        key = f"cpu:{host}"
        if len(cpu) >= 5 and min(cpu) > s.alert_cpu_percent:
            raise_alert(db, key, "high_cpu", "warning", f"CPU на {host} выше {s.alert_cpu_percent:.0f}% 5 минут",
                        server=sid or DEFAULT)
            fired += 1
        elif cpu:
            resolve_alert(db, key)
    return {"fired": fired}


def cleanup(db: Session) -> dict:
    cutoff = utcnow() - timedelta(days=get_settings().retention_days)
    n = 0
    for model, col in ((Execution, Execution.time_start), (Probe, Probe.ts), (HostMetric, HostMetric.ts),
                       (LogEvent, LogEvent.ts)):
        n += db.execute(delete(model).where(col < cutoff)).rowcount or 0
    n += db.execute(delete(Alert).where(Alert.resolved.is_(True), Alert.last_at < cutoff)).rowcount or 0
    info_cutoff = utcnow() - timedelta(days=min(get_settings().log_info_retention_days, get_settings().retention_days))
    n += db.execute(delete(LogEvent).where(LogEvent.level == "INFO", LogEvent.ts < info_cutoff)).rowcount or 0
    db.commit()
    return {"deleted": n}
