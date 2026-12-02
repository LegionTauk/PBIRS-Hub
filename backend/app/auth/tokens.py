"""Личные токены (pbix-toolkit, LLM-шлюз) и токены агентов. В БД только SHA-256."""
from __future__ import annotations

import hashlib
import secrets
from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import ApiToken, utcnow

PREFIX = {"personal": "hubp_", "agent": "huba_"}


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def issue(db: Session, kind: str, name: str, owner_sub: str = "", owner_name: str = "",
          host: str = "", days: int | None = 90) -> tuple[str, ApiToken]:
    token = PREFIX[kind] + secrets.token_urlsafe(32)
    rec = ApiToken(
        kind=kind,
        token_hash=hash_token(token),
        prefix=token[:9],
        name=name,
        owner_sub=owner_sub,
        owner_name=owner_name,
        host=host,
        expires_at=(datetime.now(timezone.utc) + timedelta(days=days)) if days else None,
    )
    db.add(rec)
    db.commit()
    return token, rec


def resolve(db: Session, token: str, kind: str) -> ApiToken | None:
    if not token.startswith(PREFIX[kind]):
        return None
    rec = db.scalar(select(ApiToken).where(ApiToken.token_hash == hash_token(token), ApiToken.kind == kind))
    if rec is None or rec.revoked:
        return None
    exp = rec.expires_at
    if exp is not None:
        if exp.tzinfo is None:
            exp = exp.replace(tzinfo=timezone.utc)
        if exp < datetime.now(timezone.utc):
            return None
    rec.last_used_at = utcnow()
    db.commit()
    return rec
