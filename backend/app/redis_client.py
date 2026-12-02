from __future__ import annotations

import json
from typing import Any

import redis

from .config import base_settings as get_settings

_client: redis.Redis | None = None


def get_redis() -> redis.Redis:
    global _client
    if _client is None:
        _client = redis.Redis.from_url(get_settings().redis_url, decode_responses=True)
    return _client


def set_redis(client: redis.Redis) -> None:
    """Для тестов: подменить клиент (fakeredis)."""
    global _client
    _client = client


def set_json(key: str, value: Any, ttl: int) -> None:
    get_redis().set(key, json.dumps(value), ex=ttl)


def get_json(key: str) -> Any:
    raw = get_redis().get(key)
    return json.loads(raw) if raw else None


def pop_json(key: str) -> Any:
    """Прочитать и сразу удалить (одноразовые значения: state OIDC)."""
    r = get_redis()
    pipe = r.pipeline()
    pipe.get(key)
    pipe.delete(key)
    raw, _ = pipe.execute()
    return json.loads(raw) if raw else None
