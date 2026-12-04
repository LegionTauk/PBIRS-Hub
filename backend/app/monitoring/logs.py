"""Журналы PBIRS в хабе: привязка записей к отчётам при приёме и анализ по отчёту (причины, вывод, что сделать)."""
from __future__ import annotations

import hashlib
import re
import time
from collections import Counter
from datetime import datetime, timedelta
from urllib.parse import unquote

from sqlalchemy import and_, func, or_, select
from sqlalchemy.orm import Session

from ..models import CatalogItem, HostMetric, LogEvent, utcnow
from .diagnose import RULES, diagnose_text, short

_RULE_INFO = {k: {"key": k, "cause": c, "advice": a} for _, k, c, a in RULES}
_STOP = set("/'\"\n\r\t?<>|;,)]}")
_cache: dict = {}  # сервер → (время, PathMatcher)


class PathMatcher:
    """Ищет в тексте пути отчётов из каталога: /Папка/Отчёт, в том числе URL-кодированные и в адресах портала."""

    def __init__(self, paths: list[str]):
        self.by_first: dict[str, list[str]] = {}
        for p in paths:
            if not p.startswith("/") or len(p) < 2:
                continue
            first = "/" + p[1:].split("/", 1)[0].lower()
            self.by_first.setdefault(first, []).append(p)
        for v in self.by_first.values():
            v.sort(key=len, reverse=True)

    def find(self, text: str) -> str:
        if not text or not self.by_first:
            return ""
        low = (unquote(text) if "%" in text else text).lower()
        best = ""
        i = low.find("/")
        while i >= 0:
            j = i + 1
            while j < len(low) and low[j] not in _STOP:
                j += 1
            cands = self.by_first.get(low[i:j].rstrip(" ."))
            if cands:
                for p in cands:
                    pl = p.lower()
                    end = i + len(pl)
                    if low.startswith(pl, i) and (end >= len(low) or not low[end].isalnum()):
                        if len(p) > len(best):
                            best = p
                        break
            i = low.find("/", i + 1)
        return best


def matcher(db: Session, ttl: float = 300, server: str = "default") -> PathMatcher:
    now = time.monotonic()
    at, m = _cache.get(server, (0.0, None))
    if m is None or now - at > ttl:
        paths = db.scalars(select(CatalogItem.path).where(CatalogItem.server == server,
                                                          CatalogItem.type != "Folder")).all()
        m = PathMatcher(list(paths))
        _cache[server] = (now, m)
    return m


def reset_cache() -> None:
    _cache.clear()


def digest(host: str, ts: datetime, source: str, message: str) -> str:
    from datetime import UTC

    t = _aware(ts).astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.%f")
    return hashlib.sha1(f"{host}|{t}|{source}|{message[:2000]}".encode()).hexdigest()


def enrich(db: Session, events: list[LogEvent]) -> int:
    """Привязать к отчётам, определить причину, отбросить повторы. Возвращает число новых записей."""
    for e in events:
        e.digest = digest(e.host, e.ts, e.source, e.message)
    known = set(db.scalars(select(LogEvent.digest).where(LogEvent.digest.in_([e.digest for e in events])))) \
        if events else set()
    added = 0
    for e in events:
        if e.digest in known:
            continue
        known.add(e.digest)
        e.server = e.server or "default"
        e.item_path = matcher(db, server=e.server).find(e.message)[:850]
        d = diagnose_text(e.message)
        e.cause = d["key"] if d else ""
        db.add(e)
        added += 1
    return added


_NORM = re.compile(r"0x[0-9a-f]+|[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}|\b\d[\d:.,/-]*\b|'[^']*'", re.I)


def signature(message: str) -> str:
    """Сообщение без чисел, GUID и значений в кавычках — чтобы группировать одинаковые ошибки."""
    return _NORM.sub("…", short(message, 300))


def agent_status(db: Session, server: str | None = None) -> dict:
    lq, mq, hq = select(func.max(LogEvent.ts)), select(func.max(HostMetric.ts)), select(HostMetric.host).distinct()
    if server:
        lq, mq, hq = (lq.where(LogEvent.server == server), mq.where(HostMetric.server == server),
                      hq.where(HostMetric.server == server))
    last_log = db.scalar(lq)
    last_metric = db.scalar(mq)
    hosts = db.scalars(hq).all()
    last = last_metric
    online = bool(last and _aware(last) > utcnow() - timedelta(minutes=15))
    return {"connected": online, "hosts": list(hosts), "last_seen": last.isoformat() if last else None,
            "last_log": last_log.isoformat() if last_log else None}


def _aware(dt: datetime) -> datetime:
    from datetime import UTC

    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


def report_logs(db: Session, path: str, since: datetime, until: datetime, error_times: list[datetime],
                include_unlinked: bool, window_s: int = 90, limit: int = 2000,
                server: str = "default") -> list[LogEvent]:
    """Записи журналов по отчёту: упоминающие отчёт и (для аудиторов) непривязанные ошибки рядом с его сбоями.
    Только с того сервера PBIRS, где опубликован отчёт."""
    cond = and_(LogEvent.item_path == path, LogEvent.ts >= since, LogEvent.ts < until)
    if include_unlinked and error_times:
        w = timedelta(seconds=window_s)
        near = or_(*[and_(LogEvent.ts >= t - w, LogEvent.ts <= t + w) for t in sorted(error_times)[-200:]])
        cond = or_(cond, and_(LogEvent.item_path == "", LogEvent.level == "ERROR", near))
    return list(db.scalars(select(LogEvent).where(LogEvent.server == server, cond)
                           .order_by(LogEvent.ts.desc()).limit(limit)))


def analyze(events: list[LogEvent], path: str, agent: dict, refresh_msgs: list[str]) -> dict:
    """Сводка по журналам и сообщениям обновлений: причины, повторяющиеся сообщения, вывод и шаги."""
    errors = [e for e in events if e.level == "ERROR"]
    causes: dict[str, dict] = {}
    for e in events:
        if not e.cause:
            continue
        c = causes.setdefault(e.cause, {**_RULE_INFO.get(e.cause, {"key": e.cause, "cause": e.cause, "advice": ""}),
                                        "count": 0, "first": e.ts, "last": e.ts, "example": short(e.message),
                                        "source": "журналы PBIRS", "where": "журналах PBIRS", "linked": 0})
        c["count"] += 1
        c["first"] = min(c["first"], e.ts)
        c["last"] = max(c["last"], e.ts)
        c["linked"] += e.item_path == path
    for msg in refresh_msgs:
        d = diagnose_text(msg)
        if not d:
            continue
        c = causes.setdefault(d["key"], {**d, "count": 0, "first": None, "last": None, "example": short(msg),
                                         "source": "ошибки обновления данных", "where": "ошибках обновления данных",
                                         "linked": 0})
        c["count"] += 1
    unknown = Counter(signature(e.message) for e in errors if not e.cause)
    examples = {signature(e.message): short(e.message, 600) for e in errors if not e.cause}
    by_day = Counter(e.ts.strftime("%Y-%m-%d") for e in errors)
    ranked = sorted(causes.values(), key=lambda c: -c["count"])
    for c in ranked:
        for k in ("first", "last"):
            c[k] = c[k].isoformat() if c[k] else None

    conclusion: list[dict] = []
    if not agent["connected"] and not events:
        conclusion.append({"level": "warn", "text": "Журналы PBIRS в хаб не поступают: агент хаба на сервере PBIRS "
                           "не установлен или не на связи. Пока анализ строится только по кодам ошибок и сообщениям "
                           "обновлений данных. Установка агента — «Администрирование → Агенты»."})
    if ranked:
        top = ranked[0]
        conclusion.append({"level": "bad", "text": (
            f"Основная причина: {top['cause']} ({top['count']} раз в {top['where']}, последний раз {_ru(top['last'])})."
            if top["last"] else f"Основная причина: {top['cause']} ({top['count']} раз в {top['where']}).")})
        conclusion.append({"level": "action", "text": f"Что сделать: {top['advice']}"})
        for c in ranked[1:3]:
            conclusion.append({"level": "warn", "text": f"Также: {c['cause']} — {c['count']} раз. {c['advice']}"})
    if unknown:
        sig, n = unknown.most_common(1)[0]
        conclusion.append({"level": "info", "text": f"{sum(unknown.values())} ошибок в журналах без известного "
                           f"шаблона; чаще всего ({n} раз): «{examples[sig][:300]}»."})
    if not conclusion:
        conclusion.append({"level": "good", "text": "В журналах PBIRS за период ошибок по этому отчёту нет."})
    return {
        "errors": len(errors), "warnings": sum(e.level == "WARN" for e in events),
        "linked": sum(e.item_path == path for e in events),
        "causes": ranked,
        "unknown": [{"signature": s, "count": n, "example": examples[s]} for s, n in unknown.most_common(10)],
        "by_day": [{"day": d, "errors": n} for d, n in sorted(by_day.items())],
        "conclusion": conclusion, "agent": agent,
    }


def _ru(iso: str) -> str:
    try:
        return datetime.fromisoformat(iso).strftime("%d.%m.%Y %H:%M UTC")
    except ValueError:
        return iso


def event_dict(e: LogEvent, path: str) -> dict:
    d = _RULE_INFO.get(e.cause)
    return {"id": e.id, "ts": e.ts.isoformat(), "server": e.server, "host": e.host, "level": e.level, "source": e.source,
            "message": e.message[:4000], "linked": e.item_path == path,
            "summary": short(unquote(e.message) if "%" in e.message else e.message, 300),
            "cause": d}
