"""Серверные сессии в Redis (BFF): в браузере только случайный id в HttpOnly-cookie."""
from __future__ import annotations

import hashlib
import json
import secrets
import time

from ..config import get_settings
from ..redis_client import get_redis

TOUCH_EVERY = 60


def _h(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def _key(sid: str) -> str:
    return f"sess:{_h(sid)}"


def create(data: dict) -> str:
    """Новый id при каждом входе (защита от фиксации сессии). Лимит сессий на пользователя."""
    s = get_settings()
    r = get_redis()
    sid = secrets.token_urlsafe(32)
    now = int(time.time())
    data = {**data, "created": now, "last": now}
    ttl = s.session_idle_minutes * 60
    r.set(_key(sid), json.dumps(data), ex=ttl)
    reg = f"usess:{_h(data['sub'])}"
    r.zadd(reg, {_h(sid): now})
    r.expire(reg, s.session_absolute_hours * 3600)
    extra = r.zcard(reg) - s.max_sessions_per_user
    if extra > 0:
        for old in r.zrange(reg, 0, extra - 1):
            r.delete(f"sess:{old}")
        r.zremrangebyrank(reg, 0, extra - 1)
    return sid


def load(sid: str) -> dict | None:
    if not sid:
        return None
    s = get_settings()
    r = get_redis()
    raw = r.get(_key(sid))
    if not raw:
        return None
    data = json.loads(raw)
    now = int(time.time())
    if now - data["created"] > s.session_absolute_hours * 3600:
        destroy(sid)
        return None
    if now - data["last"] > TOUCH_EVERY:
        data["last"] = now
        save(sid, data)
    return data


def save(sid: str, data: dict) -> None:
    get_redis().set(_key(sid), json.dumps(data), ex=get_settings().session_idle_minutes * 60)


def destroy(sid: str) -> None:
    r = get_redis()
    raw = r.get(_key(sid))
    r.delete(_key(sid))
    if raw:
        r.zrem(f"usess:{_h(json.loads(raw)['sub'])}", _h(sid))


def list_for(sub: str, current_sid: str = "") -> list[dict]:
    r = get_redis()
    cur = _h(current_sid) if current_sid else ""
    out = []
    for h in r.zrange(f"usess:{_h(sub)}", 0, -1):
        raw = r.get(f"sess:{h}")
        if not raw:
            r.zrem(f"usess:{_h(sub)}", h)
            continue
        d = json.loads(raw)
        out.append({"id": h[:12], "current": h == cur, "method": d.get("auth_method"), "ip": d.get("ip", ""),
                    "ua": d.get("ua", ""), "created": d.get("created"), "last": d.get("last")})
    return out


def destroy_others(sub: str, current_sid: str) -> int:
    r = get_redis()
    reg = f"usess:{_h(sub)}"
    keep = _h(current_sid)
    n = 0
    for h in r.zrange(reg, 0, -1):
        if h != keep:
            r.delete(f"sess:{h}")
            r.zrem(reg, h)
            n += 1
    return n


def destroy_all_for(sub: str) -> int:
    r = get_redis()
    reg = f"usess:{_h(sub)}"
    ids = r.zrange(reg, 0, -1)
    for h in ids:
        r.delete(f"sess:{h}")
    r.delete(reg)
    return len(ids)
