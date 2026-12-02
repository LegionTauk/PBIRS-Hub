"""Журнал аудита: только добавление, цепочка хешей hash = sha256(prev_hash || канонический JSON записи)."""
from __future__ import annotations

import csv
import hashlib
import io
import json
import logging
from contextvars import ContextVar
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from .models import AuditHead, AuditLog

log = logging.getLogger("audit")
request_id: ContextVar[str] = ContextVar("request_id", default="")


def _ts(dt: datetime) -> str:
    if dt.tzinfo is None:  # SQLite возвращает без пояса
        dt = dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _canonical(a: AuditLog) -> str:
    return json.dumps({"ts": _ts(a.ts), "actor": a.actor, "action": a.action, "target": a.target,
                       "ip": a.ip, "details": a.details}, sort_keys=True, ensure_ascii=False, separators=(",", ":"),
                      default=str)


def _digest(prev: str, a: AuditLog) -> str:
    return hashlib.sha256((prev + _canonical(a)).encode()).hexdigest()


def audit(db: Session, actor: str, action: str, target: str = "", ip: str = "", **details) -> None:
    """Запись идёт в текущей транзакции вызывающего и фиксирует её (операция и аудит — вместе)."""
    rid = request_id.get()
    if rid:
        details.setdefault("request_id", rid)
    details = json.loads(json.dumps(details, ensure_ascii=False, default=str))
    head = db.scalar(select(AuditHead).where(AuditHead.id == 1).with_for_update())
    if head is None:
        head = AuditHead(id=1, hash="", last_id=0)
        db.add(head)
        db.flush()
    a = AuditLog(actor=actor[:256], action=action[:64], target=str(target)[:512], ip=ip[:64], details=details,
                 ts=datetime.now(UTC), prev_hash=head.hash)
    a.hash = _digest(head.hash, a)  # до INSERT: журнал только на добавление, UPDATE запрещён триггером
    db.add(a)
    db.flush()
    head.hash, head.last_id = a.hash, a.id
    db.commit()
    log.info(json.dumps({"audit": action, "actor": actor, "target": target, "ip": ip, "details": details},
                        ensure_ascii=False, default=str))


def verify_chain(db: Session) -> dict:
    """Проверить цепочку целиком. Возвращает первую испорченную запись, если есть."""
    prev, n = "", 0
    for a in db.scalars(select(AuditLog).order_by(AuditLog.id)).yield_per(1000):
        n += 1
        if not a.hash:  # записи до включения цепочки
            continue
        if a.prev_hash != prev or _digest(prev, a) != a.hash:
            return {"ok": False, "checked": n, "broken_id": a.id, "ts": _ts(a.ts), "action": a.action}
        prev = a.hash
    head = db.get(AuditHead, 1)
    if head is not None and head.hash != prev:
        return {"ok": False, "checked": n, "broken_id": head.last_id, "reason": "head mismatch"}
    return {"ok": True, "checked": n}


def _cell(v) -> str:
    s = v if isinstance(v, str) else json.dumps(v, ensure_ascii=False, default=str)
    return "'" + s if s[:1] in ("=", "+", "-", "@", "\t", "\r") else s  # защита от формул в Excel


def to_csv(rows) -> str:
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["id", "ts", "actor", "action", "target", "ip", "details", "hash"])
    for a in rows:
        w.writerow([a.id, _ts(a.ts), _cell(a.actor), _cell(a.action), _cell(a.target), _cell(a.ip),
                    _cell(a.details), a.hash])
    return buf.getvalue()
