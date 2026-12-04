"""Сводный анализ отчётов за период: что не так и что сделать, по убыванию важности."""
from __future__ import annotations

from collections import Counter, defaultdict
from datetime import datetime, timedelta

from sqlalchemy import case, func, select
from sqlalchemy.orm import Session

from ..models import CatalogItem, Execution, RefreshPlan, RefreshRun, Subscription
from .refresh_details import diagnose_run, root_error, session_id
from ..pbirs.visibility import filter_column
from .analysis import OK_STATUS, classify, percentile
from .diagnose import diagnose_text, short

REPORT_TYPES = ["Report", "PowerBIReport", "MobileReport", "LinkedReport", "ExcelWorkbook"]
PRIORITY = {"high": 0, "medium": 1, "low": 2, "info": 3}
PHASE_ADVICE = {
    "data_ms": ("получение данных", "оптимизируйте запросы и источник: фильтры, индексы, агрегаты; для Power BI — "
                "меньше столбцов и строк в модели, импорт вместо DirectQuery, где можно"),
    "processing_ms": ("обработку на сервере", "упростите вычисления: меньше группировок и сложных выражений, "
                      "перенесите расчёты в источник"),
    "rendering_ms": ("отрисовку", "уменьшите число строк, страниц и визуальных элементов; для выгрузок в Excel/PDF — "
                     "разбейте отчёт или добавьте параметры‑фильтры"),
}


def _fmt_s(ms: float) -> str:
    return f"{ms / 1000:.1f} с"


def build(db: Session, vis, since: datetime, until: datetime) -> dict:
    """vis — видимость (Visible, None — всё). Рекомендации привязаны к паре (сервер, путь)."""
    span = until - since
    prev_since = since - span
    rows = db.execute(filter_column(select(
        Execution.server, Execution.item_path, Execution.execution_id, Execution.status, Execution.duration_ms, Execution.time_data_ms,
        Execution.time_processing_ms, Execution.time_rendering_ms, Execution.user_name, Execution.time_start)
        .where(Execution.time_start >= since, Execution.time_start < until), Execution.item_path, vis)
        .limit(500_000)).all()

    per: dict[tuple[str, str], dict] = defaultdict(lambda: {"views": set(), "err_views": set(), "ok": [], "phases": [0, 0, 0],
                                                "status": Counter(), "err_users": Counter(), "users": set()})
    hours: Counter[int] = Counter()
    for sid, path, eid, status, dur, d, pr, rn, user, ts in rows:
        r = per[(sid, path)]
        r["views"].add(eid)
        r["users"].add(user)
        hours[ts.hour] += 1
        if status == OK_STATUS:
            r["ok"].append(dur or 0)
            r["phases"][0] += d or 0
            r["phases"][1] += pr or 0
            r["phases"][2] += rn or 0
        else:
            r["err_views"].add(eid)
            r["status"][status] += 1
            r["err_users"][user] += 1

    ok_dur = case((Execution.status == OK_STATUS, Execution.duration_ms), else_=None)
    prev = {(sid, p): (int(v or 0), int(e or 0), float(a or 0)) for sid, p, v, e, a in db.execute(filter_column(select(
        Execution.server, Execution.item_path, func.count(func.distinct(Execution.execution_id)),
        func.count(func.distinct(case((Execution.status != OK_STATUS, Execution.execution_id), else_=None))),
        func.avg(ok_dur)).where(Execution.time_start >= prev_since, Execution.time_start < since)
        .group_by(Execution.server, Execution.item_path), Execution.item_path, vis)).all()}

    recs: list[dict] = []

    def add(priority, kind, key, title, detail, action, **metrics):
        sid, path = key
        recs.append({"priority": priority, "kind": kind, "server": sid, "path": path, "title": title,
                     "detail": detail, "action": action, "metrics": metrics})

    total_load: list[tuple[float, tuple[str, str]]] = []
    for path, r in per.items():
        views = len(r["views"])
        errs = len(r["err_views"])
        rate = errs / views * 100 if views else 0
        ok = r["ok"]
        avg = sum(ok) / len(ok) if ok else 0
        p95 = percentile(ok, 0.95)
        total_load.append((sum(ok), path))
        real = [(s, n) for s, n in r["status"].most_common() if classify(s)["category"] != "client"]
        client = sum(n for s, n in r["status"].items() if classify(s)["category"] == "client")

        if real and errs >= 3 and rate >= 5:
            st, n = real[0]
            c = classify(st)
            add("high" if rate >= 10 else "medium", "errors", path,
                f"Ошибки у пользователей: {rate:.0f}% просмотров",
                f"{errs} из {views} просмотров с ошибкой. Чаще всего — {c['category_label'].lower()} ({st}, {n} раз): "
                f"{c['meaning']}", c["advice"], views=views, errors=errs, error_rate=round(rate, 1))
            top_user, un = r["err_users"].most_common(1)[0]
            if errs >= 3 and un / sum(r["err_users"].values()) >= 0.8 and len(r["users"]) > 1:
                add("low", "errors_one_user", path, f"Ошибки почти только у {top_user}",
                    f"{un} из {sum(r['err_users'].values())} ошибок — у одного пользователя, у остальных отчёт работает.",
                    "Проверьте права этого пользователя и значения параметров, с которыми он открывает отчёт "
                    "(закладки, ссылки, подписки).", user=top_user)
        if ok and len(ok) >= 5 and (p95 >= 30000 or avg >= 15000):
            phases = dict(zip(("data_ms", "processing_ms", "rendering_ms"), r["phases"]))
            tot = sum(phases.values()) or 1
            k, v = max(phases.items(), key=lambda kv: kv[1])
            name, advice = PHASE_ADVICE[k]
            add("medium", "slow", path, f"Медленный отчёт: в среднем {_fmt_s(avg)}, 95% — до {_fmt_s(p95)}",
                f"{round(v / tot * 100)}% времени уходит на {name}.", advice[0].upper() + advice[1:] + ".",
                avg_ms=int(avg), p95_ms=p95, views=views)
        pv = prev.get(path)
        if pv and pv[2] and avg and pv[0] >= 5 and len(ok) >= 5 and avg >= pv[2] * 1.5 and avg - pv[2] >= 2000:
            add("medium", "slower", path, f"Стал медленнее: {_fmt_s(pv[2])} → {_fmt_s(avg)}",
                "Среднее время выросло по сравнению с предыдущим таким же периодом.",
                "Проверьте, что изменилось: новая версия отчёта, рост данных в источнике, нагрузка на сервер или "
                "источник в часы просмотров.", before_ms=int(pv[2]), after_ms=int(avg))
        if pv and pv[0] >= 5 and pv[1] / pv[0] < 0.02 and rate >= 5 and errs >= 3:
            add("high", "errors_new", path, f"Появились ошибки: было {pv[1] / pv[0] * 100:.0f}%, стало {rate:.0f}%",
                "Раньше отчёт работал почти без ошибок.",
                "Сопоставьте начало ошибок с изменениями: публикация новой версии, смена источника, паролей, прав.")
        if views >= 10 and client / views >= 0.1:
            add("low", "abandoned", path, f"Пользователи не дожидаются загрузки ({client} раз)",
                f"{client} из {views} просмотров прерваны пользователем до окончания загрузки.",
                "Ускорьте первую страницу отчёта: меньше визуальных элементов и данных при открытии, "
                "фильтры по умолчанию.")

    # Обновления данных и подписки
    for pl in db.scalars(filter_column(select(RefreshPlan).where(RefreshPlan.ok.is_(False)), RefreshPlan.item_path, vis)):
        run = db.scalar(select(RefreshRun).where(RefreshRun.server == pl.server, RefreshRun.plan_id == pl.id,
                                                 RefreshRun.ok.is_(False))
                        .order_by(RefreshRun.start_time.desc()).limit(1))
        msg = (run.message if run else "") or pl.last_status
        details = run.details if run else ""
        root = root_error(details)
        d = diagnose_run(msg, details)
        detail = (d["cause"] + " " if d else "") + f"Последний статус: {short(msg, 300)}"
        if root:
            detail = " ".join([detail, f"Первая ошибка: {short(root, 500)}"])
        add("high", "refresh", (pl.server, pl.item_path), "Не обновляются данные", detail,
            d["advice"] if d else ("Разберите первую ошибку из полного текста: остальные строки обычно её последствия."
                                   if root else "Откройте план обновления в PBIRS и посмотрите полный текст ошибки."),
            last_run=pl.last_run.isoformat() if pl.last_run else None, details=details[:4000],
            session_id=session_id(details))
    for s in db.scalars(filter_column(select(Subscription).where(Subscription.ok.is_(False),
                                                                 Subscription.active.is_(True)),
                                      Subscription.item_path, vis)):
        d = diagnose_text(s.last_status)
        add("medium", "subscription", (s.server, s.item_path), f"Подписка не доставлена: {s.description or s.owner}",
            (d["cause"] + " " if d else "") + short(s.last_status, 300),
            d["advice"] if d else "Проверьте получателей, параметры и источник данных подписки.")

    # Неиспользуемые отчёты
    unused_since = until - max(span, timedelta(days=30))
    last_view = {(sid, p): t for sid, p, t in db.execute(filter_column(
        select(Execution.server, Execution.item_path, func.max(Execution.time_start))
        .group_by(Execution.server, Execution.item_path), Execution.item_path, vis)).all()}
    unused = []
    for it in db.scalars(filter_column(select(CatalogItem).where(CatalogItem.type.in_(REPORT_TYPES)),
                                       CatalogItem.path, vis)):
        lv = last_view.get((it.server, it.path))
        if (lv is None or _aware(lv) < unused_since) and (it.modified_at is None or _aware(it.modified_at) < unused_since):
            unused.append(((it.server, it.path), lv))
    for path, lv in unused[:200]:
        add("low", "unused", path, "Не открывали ни разу за время наблюдения" if lv is None
            else f"Не открывали с {lv:%d.%m.%Y}",
            f"Нет просмотров минимум {max(span.days, 30)} дней.",
            "Уточните у владельца, нужен ли отчёт; ненужные перенесите в архивную папку — это сократит каталог и "
            "плановые обновления.")

    heavy = sorted(total_load, reverse=True)[:3]
    total = sum(t for t, _ in total_load) or 1
    for t, path in heavy:
        share = t / total * 100
        if share >= 20 and len(per) >= 3:
            add("info", "load", path, f"{share:.0f}% всего времени сервера на просмотры",
                "Этот отчёт создаёт основную нагрузку на сервер отчётов.",
                "Для paginated‑отчёта включите кэш или снимки; для Power BI — проверьте модель на лишние данные и "
                "тяжёлые меры.")

    recs.sort(key=lambda r: (PRIORITY[r["priority"]], r["kind"], r["path"], r["server"]))
    peak = [{"hour": h, "runs": n} for h, n in sorted(hours.items())]
    all_views = sum(len(r["views"]) for r in per.values())
    all_errs = sum(len(r["err_views"]) for r in per.values())
    return {
        "summary": {"reports_used": len(per), "views": all_views, "errors": all_errs,
                    "error_rate": round(all_errs / all_views * 100, 1) if all_views else 0.0,
                    "unused": len(unused), "high": sum(r["priority"] == "high" for r in recs),
                    "medium": sum(r["priority"] == "medium" for r in recs)},
        "recommendations": recs,
        "hours": peak,
        "busiest_hours": [h for h, _ in hours.most_common(3)],
    }


def _aware(dt: datetime) -> datetime:
    from datetime import UTC

    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)
