"""Журнал посещений с фильтрами, сводный анализ с рекомендациями, выгрузка в Excel, разбор ошибок через LLM."""
from __future__ import annotations

import json
from datetime import date, datetime, timedelta

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from pydantic import BaseModel
from sqlalchemy import false, func, or_, select
from sqlalchemy.orm import Session

from .. import xlsx
from ..audit import audit
from ..auth.deps import require_access, require_auditor
from ..auth.principal import Principal
from ..db import get_db
from ..models import Execution
from ..monitoring import logs, recommend
from ..monitoring.analysis import OK_STATUS, STATUS, classify
from ..pbirs import servers as srv
from ..pbirs.visibility import filter_column, restrict, visible_paths
from .. import i18n, llm
from . import monitoring

router = APIRouter(prefix="/api", tags=["analytics"])


def _period(days: int, date_from: date | None, date_to: date | None, hours: int | None = None):
    if hours and not date_from:
        return monitoring._since(hours), monitoring.utcnow()
    return monitoring._period(days, date_from, date_to)


def _exec_query(db: Session, p: Principal, since, until, errors_only=False, user="", path="", folder="",
                status="", category="", report="", server=""):
    if report and not server:  # отчёт определяется парой (сервер, путь)
        server = srv.DEFAULT
    q = filter_column(select(Execution).where(Execution.time_start >= since, Execution.time_start < until),
                      Execution.item_path, restrict(visible_paths(db, p), server))
    if errors_only:
        q = q.where(Execution.status != OK_STATUS)
    if user:
        q = q.where(func.lower(Execution.user_name).contains(user.lower()))
    if report:
        q = q.where(Execution.item_path == report)
    if path:
        q = q.where(func.lower(Execution.item_path).contains(path.lower()))
    if folder:
        f = "/" + folder.strip().strip("/")
        if f != "/":
            q = q.where(or_(Execution.item_path == f, Execution.item_path.startswith(f + "/")))
    if status:
        q = q.where(Execution.status == status)
    if category:
        codes = [c for c, v in STATUS.items() if v[0] == category]
        if category == "other":
            q = q.where(Execution.status != OK_STATUS, Execution.status.notin_(list(STATUS)))
        else:
            q = q.where(Execution.status.in_(codes) if codes else false())
    return q


class Filters:
    def __init__(self, days: int = Query(7, ge=1, le=366), date_from: date | None = None, date_to: date | None = None,
                 hours: int | None = Query(None, ge=1, le=24 * 366), errors_only: bool = False, user: str = "",
                 path: str = "", folder: str = "", status: str = "", category: str = "", tz: str = "",
                 report: str = "", server: str = Query("", max_length=32)):
        self.tz = tz
        self.since, self.until = _period(days, date_from, date_to, hours)
        self.kw = {"errors_only": errors_only, "user": user, "path": path, "folder": folder, "status": status,
                   "category": category, "report": report, "server": server}


@router.get("/executions")
def executions(f: Filters = Depends(), limit: int = Query(500, ge=1, le=5000), p: Principal = Depends(require_access),
               db: Session = Depends(get_db)):
    q = _exec_query(db, p, f.since, f.until, **f.kw)
    total = db.scalar(select(func.count()).select_from(q.subquery()))
    err = q.where(Execution.status != OK_STATUS).subquery()
    by_status = db.execute(select(err.c.status, func.count()).group_by(err.c.status)).all()
    items = [{**monitoring._exec(e), **({"error": classify(e.status)} if e.status != OK_STATUS else {})}
             for e in db.scalars(q.order_by(Execution.time_start.desc()).limit(limit))]
    return {"from": monitoring._dt(f.since), "to": monitoring._dt(f.until), "total": total, "items": items,
            "errors_by_status": [{**classify(s), "count": n} for s, n in sorted(by_status, key=lambda x: -x[1])]}


@router.get("/insights")
def insights(days: int = Query(30, ge=1, le=366), date_from: date | None = None, date_to: date | None = None,
             server: str = monitoring.SERVER_Q, p: Principal = Depends(require_access), db: Session = Depends(get_db)):
    since, until = monitoring._period(days, date_from, date_to)
    res = recommend.build(db, restrict(visible_paths(db, p), server), since, until)
    return {"from": monitoring._dt(since), "to": monitoring._dt(until), **res}


@router.get("/reports/logs")
def report_logs(path: str, days: int = Query(7, ge=1, le=366), date_from: date | None = None,
                date_to: date | None = None, level: str = "", cause: str = "", q: str = "",
                limit: int = Query(300, ge=1, le=2000), server: str = srv.DEFAULT,
                p: Principal = Depends(require_access), db: Session = Depends(get_db)):
    """Журналы PBIRS по отчёту с анализом: что случилось, почему и что сделать."""
    server = server or srv.DEFAULT
    monitoring._check_path(db, p, path, server)
    since, until = monitoring._period(days, date_from, date_to)
    err_times = list(db.scalars(select(Execution.time_start).where(
        Execution.server == server, Execution.item_path == path, Execution.time_start >= since, Execution.time_start < until,
        Execution.status != OK_STATUS).order_by(Execution.time_start.desc()).limit(500)))
    events = logs.report_logs(db, path, since, until, err_times, include_unlinked=p.sees_everything, limit=5000,
                              server=server)
    msgs = monitoring.failed_refresh_texts(db, path, since, until, server=server)
    analysis = logs.analyze(events, path, logs.agent_status(db, server), msgs)
    shown = [e for e in events if (not level or e.level == level) and (not cause or e.cause == cause)
             and (not q or q.lower() in e.message.lower())]
    return {"from": monitoring._dt(since), "to": monitoring._dt(until), "analysis": analysis,
            "total": len(shown), "items": [logs.event_dict(e, path) for e in shown[:limit]],
            "unlinked_included": p.sees_everything}


# ------------------------------------------------------------------ Excel
def _xlsx(name: str, data: bytes) -> Response:
    stamp = datetime.now().strftime("%Y%m%d-%H%M")
    return Response(data, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers={"Content-Disposition": f'attachment; filename="{name}-{stamp}.xlsx"'})


def _s(ms) -> float:
    return round((ms or 0) / 1000, 2)


def _naive(v: str | None):
    return datetime.fromisoformat(v) if v else None


@router.get("/export/executions.xlsx")
def export_executions(f: Filters = Depends(), p: Principal = Depends(require_access), db: Session = Depends(get_db)):
    q = _exec_query(db, p, f.since, f.until, **f.kw).order_by(Execution.time_start.desc())
    rows, per_status, per_report = [], {}, {}
    for e in db.scalars(q.limit(xlsx.MAX_ROWS + 1)).yield_per(5000):
        err = e.status != OK_STATUS
        c = classify(e.status) if err else None
        rows.append([e.time_start, e.time_end, e.item_path, e.user_name, e.item_action, _s(e.duration_ms),
                     _s(e.time_data_ms), _s(e.time_processing_ms), _s(e.time_rendering_ms), e.format, e.source,
                     e.row_count, e.status, "Да" if err else "", c["category_label"] if c else "",
                     c["meaning"] if c else "", c["advice"] if c else ""])
        r = per_report.setdefault(e.item_path, {"ids": set(), "err": set(), "ok": []})
        r["ids"].add(e.execution_id)
        if err:
            r["err"].add(e.execution_id)
            ps = per_status.setdefault(e.status, {"n": 0, "reports": set(), "users": set(), "last": e.time_start})
            ps["n"] += 1
            ps["reports"].add(e.item_path)
            ps["users"].add(e.user_name)
        else:
            r["ok"].append(e.duration_ms or 0)
    sheets = [("Посещения", ["Начало (UTC)", "Конец (UTC)", "Отчёт", "Пользователь", "Действие", "Всего, с",
                             "Данные, с", "Обработка, с", "Отрисовка, с", "Формат", "Источник", "Строк", "Статус",
                             "Ошибка", "Тип ошибки", "Что значит", "Что делать"], rows)]
    sheets.append(("По отчётам", ["Отчёт", "Просмотров", "С ошибкой", "% ошибок", "Среднее, с", "Мин., с", "Макс., с"],
                   [[path, len(r["ids"]), len(r["err"]), round(len(r["err"]) / len(r["ids"]) * 100, 1),
                     _s(sum(r["ok"]) / len(r["ok"])) if r["ok"] else None, _s(min(r["ok"])) if r["ok"] else None,
                     _s(max(r["ok"])) if r["ok"] else None]
                    for path, r in sorted(per_report.items(), key=lambda kv: -len(kv[1]["ids"]))]))
    if per_status:
        sheets.append(("Ошибки по типам", ["Код", "Тип", "Количество", "Отчётов", "Пользователей", "Что значит",
                                           "Что делать"],
                       [[s, classify(s)["category_label"], v["n"], len(v["reports"]), len(v["users"]),
                         classify(s)["meaning"], classify(s)["advice"]]
                        for s, v in sorted(per_status.items(), key=lambda kv: -kv[1]["n"])]))
    if f.kw["report"]:
        rsrv = f.kw["server"] or srv.DEFAULT
        monitoring._check_path(db, p, f.kw["report"], rsrv)
        d = monitoring.report_detail(path=f.kw["report"], days=7, date_from=f.since.date(),
                                     date_to=(f.until - timedelta(seconds=1)).date(), server=rsrv, p=p, db=db)
        sheets.insert(0, ("Анализ", ["Раздел", "Вывод", "Что сделать"],
                          [["Вывод", x["text"], ""] for x in d["analytics"]["insights"]]
                          + [["Журналы", x["text"], ""] for x in d["diagnosis"]["conclusion"]]
                          + [[PRIO[r["priority"]], f"{r['title']}. {r['detail']}", r["action"]]
                             for r in d["recommendations"]]))
        events = logs.report_logs(db, f.kw["report"], f.since, f.until,
                                  [_naive(r["start"]) for r in d["executions"] if r["status"] != OK_STATUS],
                                  include_unlinked=p.sees_everything, limit=50000, server=rsrv)
        sheets.append(("Журналы PBIRS", ["Время (UTC)", "Уровень", "Сервер", "Журнал", "Причина", "Что сделать",
                                         "Сообщение"],
                       [[e.ts, e.level, e.host, e.source,
                         (logs.event_dict(e, "")["cause"] or {}).get("cause", ""),
                         (logs.event_dict(e, "")["cause"] or {}).get("advice", ""), e.message] for e in events]))
    audit(db, p.username, "export.executions", rows=len(rows), **{k: v for k, v in f.kw.items() if v})
    return _xlsx("visits", xlsx.build(sheets, f.tz))


@router.get("/export/reports.xlsx")
def export_reports(days: int = Query(7, ge=1, le=366), date_from: date | None = None, date_to: date | None = None,
                   q: str = "", type: str = "", folder: str = "", errors_only: bool = False,
                   slow_ms: int = Query(0, ge=0), used: str = Query("", pattern="^(|used|unused)$"), tz: str = "",
                   server: str = monitoring.SERVER_Q, p: Principal = Depends(require_access),
                   db: Session = Depends(get_db)):
    data = monitoring.reports(days=days, date_from=date_from, date_to=date_to, q=q, type=type, folder=folder,
                              errors_only=errors_only, slow_ms=slow_ms, min_views=0, used=used, server=server, p=p,
                              db=db)
    multi = len({r["server"] for r in data["items"]}) > 1
    rows = [([r["server_name"]] if multi else []) + [r["path"], r["type"], r["views"], r["users"], _s(r["avg_ms"]) or None, _s(r["min_ms"]) or None,
             _s(r["max_ms"]) or None, r["errors"], r["error_rate"],
             r["top_error"]["category_label"] + " (" + r["top_error"]["status"] + ")" if r["top_error"] else "",
             r["top_error"]["advice"] if r["top_error"] else "",
             ("OK" if r["refresh"]["ok"] else "Ошибка: " + (r["refresh"]["status"] or "")) if r["refresh"] else "",
             _naive(r["last_view"])] for r in data["items"]]
    audit(db, p.username, "export.reports", rows=len(rows))
    return _xlsx("reports", xlsx.build([("Отчёты", (["Сервер"] if multi else []) + ["Отчёт", "Тип", "Просмотров", "Пользователей", "Среднее, с",
                                                   "Мин., с", "Макс., с", "Ошибок", "% ошибок", "Частая ошибка",
                                                   "Что делать", "Обновление данных", "Последний просмотр (UTC)"],
                                         rows)], tz))


PRIO = {"high": "Высокий", "medium": "Средний", "low": "Низкий", "info": "Для сведения"}


@router.get("/export/insights.xlsx")
def export_insights(days: int = Query(30, ge=1, le=366), date_from: date | None = None, date_to: date | None = None,
                    server: str = monitoring.SERVER_Q, p: Principal = Depends(require_access),
                    db: Session = Depends(get_db)):
    data = insights(days=days, date_from=date_from, date_to=date_to, server=server, p=p, db=db)
    names = srv.names(db)
    rows = [[PRIO[r["priority"]], r["path"] if r["server"] == srv.DEFAULT else f"{names.get(r['server'], r['server'])}: {r['path']}",
             r["title"], r["detail"], r["action"]] for r in data["recommendations"]]
    audit(db, p.username, "export.insights", rows=len(rows))
    return _xlsx("recommendations", xlsx.build([("Рекомендации", ["Важность", "Отчёт", "Проблема", "Подробности",
                                                                 "Что сделать"], rows)]))


# ------------------------------------------------------------------ разбор через LLM
class ExplainIn(BaseModel):
    path: str
    server: str = srv.DEFAULT
    days: int = 7
    date_from: date | None = None
    date_to: date | None = None


@router.post("/reports/explain")
def explain(body: ExplainIn, p: Principal = Depends(require_access), db: Session = Depends(get_db)):
    """Вывод по ошибкам отчёта от LLM хаба: статистика, разбор по правилам и строки журналов PBIRS."""
    d = monitoring.report_detail(path=body.path, days=body.days, date_from=body.date_from, date_to=body.date_to,
                                 server=body.server or srv.DEFAULT, p=p, db=db)
    a = d["analytics"]
    facts = {
        "отчёт": body.path, "период": [d["from"], d["to"]], "просмотров": a["views"],
        "доля_ошибок_%": a["error_rate"], "время_мс": a["duration"], "фазы_мс": a["phases"],
        "ошибки": [{k: e[k] for k in ("status", "category_label", "count", "users", "formats")} for e in a["errors"]],
        "по_дням": a["trend"][-14:],
        "причины_по_журналам_и_обновлениям": [{k: x[k] for k in ("cause", "count", "source", "example")}
                                              for x in d["diagnosis"]["causes"]],
        "нераспознанные_ошибки_журналов": [{k: x[k] for k in ("count", "example")} for x in d["diagnosis"]["unknown"][:5]],
        "журналы_pbirs": [f"{x['ts']} {x['level']} {x['source']}: {x['message'][:1500]}"
                          for x in d["diagnosis"]["recent"][:20]],
        "ошибки_обновления_данных": [{k: r[k] for k in ("start", "end", "status", "message")}
                                     | {"details": r["details"][:3000]}
                                     for r in d["refreshes"] if not r["ok"]][:5],
        "рекомендации": [{k: x[k] for k in ("title", "detail", "action")} for x in d["recommendations"]],
    }
    if i18n.LANG.get() == "en":
        keys = ["report", "period", "views", "error_rate_%", "time_ms", "phases_ms", "errors", "by_day",
                "causes_from_logs_and_refreshes", "unrecognized_log_errors", "pbirs_logs", "data_refresh_errors",
                "recommendations"]
        facts = i18n.walk(dict(zip(keys, facts.values())))
        intro = ("You are a Power BI Report Server expert. From the report monitoring data, give a short conclusion in "
                 "English: 1) what is happening; 2) the most likely causes, based on error codes, the full text of data "
                 "refresh errors and log lines; "
                 "3) concrete steps to check and fix, in order. Do not invent facts that are not in the data; if there "
                 "is too little data, say so and suggest what to collect. Labels like <user1>, <host2> are hidden "
                 "values; keep them as they are.\n\nData:\n")
    else:
        intro = ("Ты эксперт по Power BI Report Server. По данным мониторинга отчёта дай короткий вывод на русском: "
                 "1) что происходит; 2) наиболее вероятные причины с опорой на коды ошибок, полный текст ошибок обновления "
                 "данных и строки журналов; "
                 "3) конкретные шаги, что проверить и исправить, по порядку. Не выдумывай факты, которых нет в данных; "
                 "если данных мало, так и скажи и предложи, что собрать. Метки вида <user1>, <host2> — скрытые "
                 "значения, оставляй их как есть.\n\nДанные:\n")
    prompt = intro + json.dumps(facts, ensure_ascii=False, default=str)[:30000]
    try:
        res = llm.complete(prompt, p.username, sensitive=_people(d))
    except llm.LlmUnavailable as e:
        audit(db, p.username, "report.explain", target=body.path, source="rules")
        return {"source": "rules", "model": None, "text": _rules_text(d), "reasons": e.reasons}
    audit(db, p.username, "report.explain", target=body.path, model=res["model"], source=res["provider"],
          masked=res["masked"])
    return {"source": res["provider"], "model": res["model"], "text": res["text"], "masked": res["masked"],
            "reasons": res["skipped"]}


def _people(d: dict) -> list[str]:
    """Логины из данных отчёта — их прячем от внешней LLM."""
    out: set[str] = set()

    def walk(v, key=""):
        if isinstance(v, dict):
            for k, x in v.items():
                walk(x, k)
        elif isinstance(v, list):
            for x in v:
                walk(x, key)
        elif isinstance(v, str) and key in ("user", "user_name", "users", "owner", "username"):
            out.add(v)

    walk(d)
    return sorted(out)


def _rules_text(d: dict) -> str:
    """Вывод без LLM: заключение по журналам и рекомендации по правилам, текстом."""
    lines: list[str] = []
    a = d["analytics"]
    lines.append(f"Отчёт открывали {a['views']} раз, доля ошибок {a['error_rate']}%.")
    for c in d["diagnosis"]["conclusion"]:
        if c["level"] != "good" or len(d["diagnosis"]["conclusion"]) == 1:
            lines.append(c["text"])
    recs = d["recommendations"]
    if recs:
        lines.append("")
        lines.append("Что сделать, по важности:")
        for i, r in enumerate(recs[:8], 1):
            lines.append(f"{i}. {r['title']}. {r['detail']} {r['action']}".strip())
    elif not a["errors"]:
        lines.append("Проблем по правилам не найдено.")
    return "\n".join(lines)
