"""Полный текст ошибок плановых обновлений Power BI-отчётов.

В портале PBIRS это «Показать сведения об ошибке»: SessionID и ошибки движка ([0] … [N]). Текст берём из истории
плана обновления (REST CacheRefreshPlans(id)/History, поле Details), а если REST его не отдал — из базы каталога
(dbo.SubscriptionHistory.Details). По SessionID и времени запуска к обновлению подбираются строки журналов PBIRS."""
from __future__ import annotations

import json
import logging
import re
import time
from datetime import UTC, datetime, timedelta

from sqlalchemy import and_, or_, select
from sqlalchemy.orm import Session

from ..models import LogEvent, RefreshRun
from .diagnose import diagnose_text

log = logging.getLogger(__name__)

# имена поля с подробностями в разных сборках PBIRS
_DETAIL_KEYS = ("Details", "ErrorDetails", "DetailedMessage", "Detail", "ExtendedMessage")
_SESSION = re.compile(r"session\s*id\s*[:=]\s*([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})", re.I)
_LINE = re.compile(r"^\s*\[(\d+)\]\s*(?:-?\d+\s*:\s*)?(.*)$")
# журналы, куда PBIRS пишет обновление моделей
_REFRESH_SOURCES = ("rspowerbi", "msmdsrv", "reportserverservice", "rshostingservice", "eventlog")
MAX_DETAILS = 20000


def history_details(h: dict) -> str:
    """Подробности ошибки из записи истории плана обновления (REST)."""
    for k in _DETAIL_KEYS:
        v = h.get(k)
        if not v:
            continue
        if isinstance(v, str):
            return v[:MAX_DETAILS]
        return json.dumps(v, ensure_ascii=False)[:MAX_DETAILS]
    return ""


_retried: set[tuple[str, str]] = set()


def needs_details(db: Session, plan_id: str, plan_ok: bool, server: str = "default") -> bool:
    """Перечитать историю плана один раз за работу процесса, если у упавшего запуска ещё нет подробностей
    (запуски, собранные до появления поля details)."""
    if plan_ok or (server, plan_id) in _retried:
        return False
    _retried.add((server, plan_id))
    return db.scalar(select(RefreshRun.id).where(RefreshRun.server == server, RefreshRun.plan_id == plan_id,
                                                 RefreshRun.ok.is_(False),
                                                 RefreshRun.details == "").limit(1)) is not None


def session_id(text: str) -> str:
    m = _SESSION.search(text or "")
    return m.group(1).lower() if m else ""


def error_lines(details: str) -> list[str]:
    """Ошибки движка по строкам: «[0] -1055784932: Expression.Error: …» → «Expression.Error: …»."""
    out = []
    for line in (details or "").splitlines():
        m = _LINE.match(line)
        if m and m.group(2).strip():
            out.append(m.group(2).strip())
    return out


def root_error(details: str) -> str:
    """Первая ошибка ([0]) — обычно первопричина; остальные («команда отменена…») — её последствия."""
    lines = error_lines(details)
    if lines:
        return lines[0]
    return next((ln.strip() for ln in (details or "").splitlines()
                 if ln.strip() and not _SESSION.search(ln)), "")


def full_text(r: RefreshRun) -> str:
    """Сообщение и подробности одним текстом — для разбора причин и LLM."""
    return "\n".join(x for x in (r.message, r.details) if x)


def diagnose_run(message: str, details: str) -> dict | None:
    """Причина по первой ошибке из подробностей, затем по всему тексту."""
    root = root_error(details)
    return (diagnose_text(root) if root else None) or diagnose_text(details) or diagnose_text(message)


# ------------------------------------------------------------------ подробности из базы каталога
SQL_HISTORY = """
SELECT TOP (500) *
FROM dbo.SubscriptionHistory
WHERE SubscriptionID IN ({ids}) AND StartTime > ?
ORDER BY StartTime DESC
"""


_sql_backoff: dict[str, float] = {}


def fill_from_catalog(db: Session, fetch=None, days: int = 14, server: str = "default", dsn: str | None = None) -> dict:
    """Дописать подробности упавших обновлений из dbo.SubscriptionHistory, если REST их не отдал.

    Ничего не делает, если строка подключения к ReportServer не задана; нет прав — возвращает подсказку."""
    from ..config import get_settings

    if fetch is None and (not (dsn or (get_settings().pbirs_sql_dsn if server == "default" else ""))
                          or time.monotonic() < _sql_backoff.get(server, 0.0)):
        return {"filled": 0}
    since = datetime.now(UTC) - timedelta(days=days)
    runs = list(db.scalars(select(RefreshRun).where(RefreshRun.server == server, RefreshRun.ok.is_(False),
                                                    RefreshRun.details == "",
                                                    RefreshRun.start_time >= since).limit(500)))
    if not runs:
        return {"filled": 0}
    plan_ids = sorted({r.plan_id for r in runs})[:100]
    try:
        rows = fetch(plan_ids, since) if fetch else _fetch_history(plan_ids, since, dsn)
    except Exception as e:  # noqa: BLE001
        from ..pbirs import catalogdb

        log.info("SubscriptionHistory unavailable: %s", e)
        _sql_backoff[server] = time.monotonic() + 3600  # не стучимся в недоступную базу каждый цикл
        return {"filled": 0, "error": catalogdb.explain(e)}
    filled = 0
    by_plan: dict[str, list[RefreshRun]] = {}
    for r in runs:
        by_plan.setdefault(r.plan_id, []).append(r)
    for row in rows:
        row = {str(k).lower(): v for k, v in row.items()}
        details = row.get("details")
        if not details:
            continue
        pid = str(row.get("subscriptionid") or "").lower()
        hid = str(row.get("subscriptionhistoryid") or "")
        cands = by_plan.get(pid) or []
        run = next((r for r in cands if r.id.endswith(f":{hid}")), None) if hid else None
        run = run or _closest(cands, row.get("starttime"))
        if run is None or run.details:
            continue
        run.details = str(details)[:MAX_DETAILS]
        filled += 1
    db.commit()
    return {"filled": filled}


def _closest(runs: list[RefreshRun], start) -> RefreshRun | None:
    """Запуск с тем же временем начала. В базе время сервера без пояса, поэтому сравниваем с точностью до
    сдвига часового пояса (кратного 15 минутам) и 5 секунд."""
    if not isinstance(start, datetime):
        return None
    s = start.replace(tzinfo=None)
    best, best_d = None, 6.0
    for r in runs:
        if r.details or r.start_time is None:
            continue
        t = r.start_time.astimezone(UTC).replace(tzinfo=None) if r.start_time.tzinfo else r.start_time
        diff = abs((t - s).total_seconds())
        if diff > 15 * 3600:
            continue
        d = diff % 900
        d = min(d, 900 - d)
        if d < best_d:
            best, best_d = r, d
    return best


def _fetch_history(plan_ids: list[str], since: datetime, dsn: str | None = None) -> list[dict]:
    from ..pbirs import catalogdb

    sql = SQL_HISTORY.format(ids=", ".join("?" for _ in plan_ids))
    with catalogdb.connect(dsn) as conn:
        cur = conn.cursor()
        cur.execute(sql, *plan_ids, since.replace(tzinfo=None))
        cols = [c[0] for c in cur.description]
        return [dict(zip(cols, row)) for row in cur.fetchall()]


# ------------------------------------------------------------------ журнал обновления
def run_logs(db: Session, run: RefreshRun, include_unlinked: bool, pad_s: int = 60, limit: int = 300) -> list[LogEvent]:
    """Строки журналов PBIRS по запуску обновления: с его SessionID или про его отчёт во время запуска,
    а для администраторов и аудиторов — также ошибки движка обновления (RSPowerBI, msmdsrv…) в это время."""
    sid = session_id(run.details) or session_id(run.message)
    conds = []
    if sid:
        conds.append(LogEvent.message.ilike(f"%{sid}%"))
    if run.start_time:
        start = run.start_time - timedelta(seconds=pad_s)
        end = (run.end_time or run.start_time) + timedelta(seconds=pad_s)
        during = and_(LogEvent.ts >= start, LogEvent.ts <= end)
        conds.append(and_(during, LogEvent.item_path == run.item_path))
        if include_unlinked:
            conds.append(and_(during, LogEvent.item_path == "",
                              or_(*[LogEvent.source.ilike(f"{s}%") for s in _REFRESH_SOURCES])))
    if not conds:
        return []
    return list(db.scalars(select(LogEvent).where(LogEvent.server == run.server, or_(*conds))
                           .order_by(LogEvent.ts).limit(limit)))
