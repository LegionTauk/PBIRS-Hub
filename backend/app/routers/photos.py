"""Выдача фото сотрудников: только вошедшим, ETag/304, без исполнения содержимого."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from sqlalchemy.orm import Session

from ..auth.deps import current_principal
from ..auth.principal import Principal
from ..config import get_settings
from ..db import get_db
from ..models import DirectoryUser, UserPhoto

router = APIRouter(prefix="/api/photos", tags=["photos"])


@router.get("/{sub}")
def photo(sub: str, request: Request, _: Principal = Depends(current_principal), db: Session = Depends(get_db)):
    if not get_settings().photos_enabled:
        raise HTTPException(404)
    u = db.get(DirectoryUser, sub)
    if u is not None and not u.enabled:  # уволенным и отключённым — не отдаём
        raise HTTPException(404)
    rec = db.get(UserPhoto, sub)
    if rec is None:
        raise HTTPException(404)
    etag = f'"{rec.sha256[:32]}"'
    headers = {"ETag": etag, "Cache-Control": "private, no-cache", "X-Content-Type-Options": "nosniff",
               "Content-Security-Policy": "default-src 'none'"}
    if request.headers.get("if-none-match") == etag:
        return Response(status_code=304, headers=headers)
    return Response(content=rec.data, media_type=rec.content_type, headers=headers)
