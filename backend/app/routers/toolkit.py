"""Набор для .pbix: личные токены, конфигурация и LLM-шлюз (OpenAI-совместимый)."""
from __future__ import annotations

import json
import time

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..tls import context as tls_context
from ..audit import audit
from ..auth import tokens
from ..auth.deps import require_toolkit
from ..auth.principal import Principal
from ..config import get_settings
from ..db import get_db, session_scope
from ..models import ApiToken, LlmUsage

router = APIRouter(tags=["toolkit"])
MAX_BODY = 4 * 1024 * 1024


def _dt(v):
    return v.isoformat() if v else None


# ------------------------------------------------------------------ личные токены
class TokenIn(BaseModel):
    name: str = Field(min_length=1, max_length=128)
    days: int = Field(default=90, ge=1, le=365)


@router.get("/api/toolkit/tokens")
def my_tokens(p: Principal = Depends(require_toolkit), db: Session = Depends(get_db)):
    rows = db.scalars(select(ApiToken).where(ApiToken.kind == "personal", ApiToken.owner_sub == p.sub)
                      .order_by(ApiToken.created_at.desc()))
    return {"items": [{"id": t.id, "name": t.name, "prefix": t.prefix, "revoked": t.revoked,
                       "expires_at": _dt(t.expires_at), "last_used_at": _dt(t.last_used_at),
                       "created_at": _dt(t.created_at)} for t in rows]}


@router.post("/api/toolkit/tokens")
def create_token(body: TokenIn, request: Request, p: Principal = Depends(require_toolkit),
                 db: Session = Depends(get_db)):
    if p.via_token:
        raise HTTPException(403, "a token cannot create tokens")
    token, rec = tokens.issue(db, "personal", body.name, owner_sub=p.sub, owner_name=p.username, days=body.days)
    audit(db, p.username, "token.create", body.name, days=body.days)
    return {"id": rec.id, "token": token, "expires_at": _dt(rec.expires_at)}


@router.delete("/api/toolkit/tokens/{token_id}")
def revoke_token(token_id: int, p: Principal = Depends(require_toolkit), db: Session = Depends(get_db)):
    t = db.get(ApiToken, token_id)
    if t is None or t.kind != "personal" or (t.owner_sub != p.sub and not p.is_admin):
        raise HTTPException(404)
    t.revoked = True
    db.commit()
    audit(db, p.username, "token.revoke", t.name)
    return {"ok": True}


@router.get("/api/toolkit/config")
def toolkit_config(p: Principal = Depends(require_toolkit)):
    """Готовый pbix-toolkit.json (без токена: его пользователь вставляет сам)."""
    s = get_settings()
    return {
        "Llm": {
            "BaseUrl": f"{s.public_url}/llm/v1",
            "ApiKey": "<вставьте личный токен hubp_…>",
            "Model": s.llm_default_model or (s.llm_models[0] if s.llm_models else ""),
        },
        "Safety": {"AllowWrite": False, "MaxRows": 50, "MetadataOnly": False},
    }


# ------------------------------------------------------------------ LLM-шлюз
def _upstream_headers() -> dict:
    s = get_settings()
    h = {"Content-Type": "application/json"}
    if s.llm_api_key:
        h["Authorization"] = f"Bearer {s.llm_api_key}"
    return h


def _log_usage(user: str, model: str, usage: dict | None, started: float, status: int) -> None:
    with session_scope() as db:
        db.add(LlmUsage(user=user, model=model, prompt_tokens=int((usage or {}).get("prompt_tokens") or 0),
                        completion_tokens=int((usage or {}).get("completion_tokens") or 0),
                        duration_ms=int((time.perf_counter() - started) * 1000), status=status))
        db.commit()


@router.get("/llm/v1/models")
def llm_models(p: Principal = Depends(require_toolkit)):
    s = get_settings()
    if not s.llm_enabled:
        raise HTTPException(503, "LLM gateway is disabled")
    if s.llm_models:
        return {"object": "list", "data": [{"id": m, "object": "model", "owned_by": "pbirs-hub"} for m in s.llm_models]}
    r = httpx.get(f"{s.llm_base_url.rstrip('/')}/models", headers=_upstream_headers(), timeout=30, verify=tls_context())
    return JSONResponse(r.json(), status_code=r.status_code)


@router.post("/llm/v1/chat/completions")
async def llm_chat(request: Request, p: Principal = Depends(require_toolkit)):
    s = get_settings()
    if not s.llm_enabled:
        raise HTTPException(503, "LLM gateway is disabled")
    raw = await request.body()
    if len(raw) > MAX_BODY:
        raise HTTPException(413, "request too large")
    try:
        body = json.loads(raw)
    except ValueError as e:
        raise HTTPException(400, "invalid JSON") from e
    model = body.get("model") or s.llm_default_model
    if not model:
        raise HTTPException(400, "model is required")
    if s.llm_models and model not in s.llm_models:
        raise HTTPException(403, f"model {model} is not allowed")
    body["model"] = model
    body.pop("user", None)
    body["user"] = p.username  # для журналов провайдера
    url = f"{s.llm_base_url.rstrip('/')}/chat/completions"
    started = time.perf_counter()

    if not body.get("stream"):
        async with httpx.AsyncClient(timeout=s.llm_timeout_seconds, verify=tls_context()) as client:
            r = await client.post(url, json=body, headers=_upstream_headers())
        try:
            data = r.json()
        except ValueError:
            data = {"error": {"message": r.text[:2000]}}
        _log_usage(p.username, model, data.get("usage") if isinstance(data, dict) else None, started, r.status_code)
        return JSONResponse(data, status_code=r.status_code)

    body.setdefault("stream_options", {})["include_usage"] = True

    async def relay():
        usage = None
        status = 0
        async with httpx.AsyncClient(timeout=s.llm_timeout_seconds, verify=tls_context()) as client:
            async with client.stream("POST", url, json=body, headers=_upstream_headers()) as r:
                status = r.status_code
                async for line in r.aiter_lines():
                    if line.startswith("data: ") and '"usage"' in line:
                        try:
                            usage = json.loads(line[6:]).get("usage") or usage
                        except ValueError:
                            pass
                    yield (line + "\n").encode()
        _log_usage(p.username, model, usage, started, status)

    return StreamingResponse(relay(), media_type="text/event-stream")
