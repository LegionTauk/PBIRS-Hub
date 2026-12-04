"""Приём данных от Windows-агента (только исходящие запросы со стороны сервера PBIRS)."""
from __future__ import annotations

from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from ..auth import tokens
from ..db import get_db
from ..models import HostMetric, LogEvent, ServiceState, utcnow
from ..monitoring import logs
from ..monitoring.alerts import raise_alert, resolve_alert

router = APIRouter(prefix="/api/agent", tags=["agent"])


class ServiceItem(BaseModel):
    name: str = Field(max_length=128)
    status: str = Field(max_length=32)


class LogItem(BaseModel):
    ts: datetime
    level: str = Field(default="ERROR", max_length=16)
    source: str = Field(default="", max_length=256)
    message: str = Field(max_length=32000)


class Ingest(BaseModel):
    host: str = Field(max_length=256)
    ts: datetime
    metrics: dict[str, float] = Field(default_factory=dict, max_length=200)
    services: list[ServiceItem] = Field(default_factory=list, max_length=50)
    logs: list[LogItem] = Field(default_factory=list, max_length=2000)
    agent_version: str = Field(default="", max_length=32)


@router.post("/ingest")
def ingest(body: Ingest, request: Request, db: Session = Depends(get_db)):
    auth = request.headers.get("authorization", "")
    rec = tokens.resolve(db, auth[7:].strip(), "agent") if auth.lower().startswith("bearer ") else None
    if rec is None:
        raise HTTPException(401, "invalid agent token")
    if rec.host and rec.host.lower() != body.host.lower():
        raise HTTPException(403, "token is bound to another host")
    sid = rec.server or "default"  # сервер PBIRS, к которому привязан токен агента
    ts = body.ts if body.ts.tzinfo else body.ts.replace(tzinfo=timezone.utc)
    ts = min(ts, utcnow())  # не доверяем часам агента «из будущего»
    for name, value in body.metrics.items():
        db.add(HostMetric(server=sid, host=body.host, ts=ts, name=name[:128], value=float(value)))
    for s in body.services:
        db.merge(ServiceState(server=sid, host=body.host, service=s.name, status=s.status, ts=ts))
        key = f"service:{body.host}:{s.name}"
        if s.status.lower() in ("running",):
            resolve_alert(db, key)
        else:
            raise_alert(db, key, "service_down", "critical", f"Служба {s.name} на {body.host}: {s.status}", server=sid)
    events = []
    for e in body.logs:
        lts = e.ts if e.ts.tzinfo else e.ts.replace(tzinfo=timezone.utc)
        events.append(LogEvent(server=sid, host=body.host, ts=min(lts, utcnow()), level=e.level.upper()[:16], source=e.source,
                               message=e.message))
    added = logs.enrich(db, events)
    db.commit()
    return {"ok": True, "logs": added}
