"""Фото сотрудников: Keycloak (claim picture), затем AD (thumbnailPhoto/jpegPhoto).

Картинка принимается только по содержимому (JPEG/PNG/GIF/WebP), ссылка скачивается только с разрешённых
серверов, без перенаправлений, с сертификатами УЦ. Загрузка при входе идёт в фоне.
"""
from __future__ import annotations

import base64
import binascii
import hashlib
import ipaddress
import logging
import re
import threading
import time
import uuid
from urllib.parse import urlsplit

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from .config import get_settings
from .models import DirectoryUser, UserPhoto, utcnow

log = logging.getLogger(__name__)
LAST_ERROR_KEY, LAST_RUN_KEY = "photos:last_error", "photos:last_run"


class PhotoError(ValueError):
    pass


def sniff(data: bytes) -> str | None:
    if data[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return "image/gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return None


def check_image(data: bytes) -> str:
    limit = get_settings().photo_max_kb * 1024
    if not data:
        raise PhotoError("пустое значение")
    if len(data) > limit:
        raise PhotoError(f"больше {get_settings().photo_max_kb} КБ")
    ct = sniff(data)
    if ct is None:
        raise PhotoError("не картинка JPEG/PNG/GIF/WebP (SVG и HTML не принимаются)")
    return ct


def _host_allowed(host: str) -> bool:
    s = get_settings()
    host = host.lower().rstrip(".")
    try:
        ip = ipaddress.ip_address(host)
        if ip.is_link_local or ip.is_loopback or ip.is_unspecified or ip.is_multicast:
            return False
    except ValueError:
        pass
    allowed = [h.lower() for h in s.photo_allowed_hosts]
    if not allowed:
        kc = urlsplit(s.oidc_issuer).hostname or ""
        allowed = [kc.lower()] if kc else []
    for a in allowed:
        if a.startswith("*.") and host.endswith(a[1:]) and host != a[2:]:
            return True
        if host == a:
            return True
    return False


_B64 = re.compile(r"^[A-Za-z0-9+/=\s]+$")


def decode_value(value: str) -> tuple[str, bytes | str]:
    """('bytes', данные) для data: и base64, ('url', адрес) для ссылки. JPEG в base64 начинается с /9j/ — это не путь."""
    v = (value or "").strip()
    if not v:
        raise PhotoError("пусто")
    if v.startswith("data:"):
        m = re.match(r"^data:image/[\w.+-]+;base64,(.+)$", v, flags=re.S)
        if not m:
            raise PhotoError("data: URI без base64-картинки")
        v = m.group(1)
    elif v.lower().startswith(("https://", "http://")):
        return "url", v
    if not _B64.match(v):
        raise PhotoError("не ссылка https:// и не base64")
    try:
        return "bytes", base64.b64decode(re.sub(r"\s+", "", v), validate=True)
    except (binascii.Error, ValueError) as e:
        raise PhotoError("base64 не декодируется") from e


def fetch_url(url: str) -> bytes:
    from .tls import context, humanize

    u = urlsplit(url)
    if u.scheme != "https":
        raise PhotoError("ссылка только https://")
    if not u.hostname or not _host_allowed(u.hostname):
        raise PhotoError(f"сервер {u.hostname} не в списке разрешённых")
    limit = get_settings().photo_max_kb * 1024
    try:
        with httpx.stream("GET", url, timeout=10, follow_redirects=False, verify=context()) as r:
            if 300 <= r.status_code < 400:
                raise PhotoError("перенаправления запрещены")
            if r.status_code != 200:
                raise PhotoError(f"HTTP {r.status_code}")
            buf = bytearray()
            for chunk in r.iter_bytes():
                buf += chunk
                if len(buf) > limit:
                    raise PhotoError(f"больше {get_settings().photo_max_kb} КБ")
            return bytes(buf)
    except httpx.HTTPError as e:
        raise PhotoError(humanize(e)) from e


def from_value(value: str) -> tuple[bytes, str]:
    kind, v = decode_value(value)
    data = fetch_url(v) if kind == "url" else v
    return data, check_image(data)


# ------------------------------------------------------------------ хранение
def store(db: Session, sub: str, data: bytes, source: str) -> bool:
    ct = check_image(data)
    digest = hashlib.sha256(data).hexdigest()
    rec = db.get(UserPhoto, sub)
    if rec is not None and rec.sha256 == digest and rec.source == source:
        return False
    rec = rec or UserPhoto(sub=sub)
    rec.data, rec.content_type, rec.source, rec.sha256, rec.updated_at = data, ct, source, digest, utcnow()
    db.merge(rec)
    db.commit()
    return True


def remove(db: Session, sub: str) -> None:
    rec = db.get(UserPhoto, sub)
    if rec is not None:
        db.delete(rec)
        db.commit()


def _note_error(msg: str) -> None:
    try:
        from .redis_client import get_redis

        get_redis().set(LAST_ERROR_KEY, f"{utcnow().isoformat()} {msg}"[:500], ex=7 * 86400)
    except Exception:  # noqa: BLE001
        pass


# ------------------------------------------------------------------ AD
def ad_photo(conn, guid: str | None = None, dn: str | None = None) -> bytes | None:
    from .auth.directory import users_base

    s = get_settings()
    attrs = list(s.photo_ldap_attributes)
    if dn:
        conn.search(dn, "(objectClass=*)", search_scope="BASE", attributes=attrs)
    else:
        import uuid

        esc = "".join(f"\\{b:02x}" for b in uuid.UUID(guid).bytes_le)
        conn.search(users_base(), f"(objectGUID={esc})", attributes=attrs, size_limit=2)
    hits = [e for e in conn.response if e.get("type") == "searchResEntry"]
    if len(hits) != 1:
        return None
    raw = hits[0].get("raw_attributes", {})
    for a in attrs:
        vals = raw.get(a) or []
        if vals and vals[0]:
            return vals[0]
    return None


def refresh_from_ad(db: Session, guid: str, dn: str | None = None) -> str:
    from .auth import directory

    svc = directory.service_connection()
    try:
        data = ad_photo(svc, guid=guid, dn=dn)
    finally:
        svc.unbind()
    if data is None:
        remove(db, guid)
        return "нет фото в AD"
    store(db, guid, data, "ad")
    return "ok"


# ------------------------------------------------------------------ при входе (в фоне)
def on_login(sub: str, claims: dict | None = None, access_token: str = "", dn: str | None = None,
             ad_linked: bool = False) -> None:
    s = get_settings()
    if not s.photos_enabled:
        return

    def run():
        from .db import session_scope
        from .settings_store import use_settings

        with use_settings(s), session_scope() as db:
            try:
                value = None
                if claims is not None:
                    value = claims.get(s.photo_oidc_claim)
                    if not value and access_token:
                        try:
                            from .auth import oidc

                            value = oidc.userinfo(access_token).get(s.photo_oidc_claim)
                        except Exception:  # noqa: BLE001
                            value = None
                if value:
                    try:
                        data, _ = from_value(str(value))
                        store(db, sub, data, "keycloak")
                        return
                    except PhotoError as e:
                        _note_error(f"{sub}: Keycloak: {e}")
                if ad_linked and s.ldap_enabled:
                    refresh_from_ad(db, sub, dn)
                elif claims is not None:
                    remove(db, sub)
            except Exception as e:  # noqa: BLE001
                _note_error(f"{sub}: {e}")
                log.info("photo on login failed: %s", e)

    threading.Thread(target=run, name="photo-login", daemon=True).start()


# ------------------------------------------------------------------ регламентное обновление из AD
def sync_from_ad(db: Session) -> dict:
    """Фото из AD для всех сотрудников зеркала. Фото из Keycloak не перезаписываем, пока Keycloak включён."""
    from ldap3.utils.conv import escape_filter_chars

    from .auth import directory

    s = get_settings()
    if not (s.photos_enabled and s.ldap_enabled):
        return {"skipped": "выключено"}
    if db.bind.dialect.name == "postgresql":  # одна копия на кластер
        from sqlalchemy import text

        if not db.execute(text("SELECT pg_try_advisory_lock(7311002)")).scalar():
            return {"skipped": "идёт в другом процессе"}
    started = time.monotonic()
    stats = {"updated": 0, "removed": 0, "kept_keycloak": 0, "errors": 0}
    svc = directory.service_connection()
    try:
        attrs = list(s.photo_ldap_attributes)
        has = "(|" + "".join(f"({escape_filter_chars(a)}=*)" for a in attrs) + ")"
        with_photo = set()
        for e in svc.extend.standard.paged_search(directory.users_base(), f"(&{s.ldap_user_filter}{has})",
                                                  attributes=["objectGUID"], paged_size=500, generator=True):
            if e.get("type") == "searchResEntry":
                with_photo.add(directory._guid(e["raw_attributes"]["objectGUID"][0]))
        mirror = {u.guid: u for u in db.scalars(select(DirectoryUser))}
        existing = {p.sub: p.source for p in db.scalars(select(UserPhoto))}
        todo = [g for g in mirror if g in with_photo and mirror[g].enabled]
        for i in range(0, len(todo), 50):  # порциями, без загрузки всего каталога в память
            batch = todo[i:i + 50]
            flt = "(|" + "".join("(objectGUID=" + "".join(f"\\{b:02x}" for b in uuid.UUID(g).bytes_le)
                                 + ")" for g in batch) + ")"
            svc.search(directory.users_base(), flt, attributes=["objectGUID"] + attrs)
            for e in svc.response:
                if e.get("type") != "searchResEntry":
                    continue
                g = directory._guid(e["raw_attributes"]["objectGUID"][0])
                if existing.get(g) == "keycloak" and s.oidc_enabled:
                    stats["kept_keycloak"] += 1
                    continue
                data = next((e["raw_attributes"][a][0] for a in attrs if e["raw_attributes"].get(a)), None)
                try:
                    if data and store(db, g, data, "ad"):
                        stats["updated"] += 1
                except PhotoError as err:
                    stats["errors"] += 1
                    _note_error(f"{mirror[g].sam}: AD: {err}")
        for g, src in existing.items():
            u = mirror.get(g)
            gone = u is not None and (not u.enabled or (g not in with_photo and src == "ad"))
            if gone:
                remove(db, g)
                stats["removed"] += 1
    finally:
        svc.unbind()
        if db.bind.dialect.name == "postgresql":
            from sqlalchemy import text

            db.execute(text("SELECT pg_advisory_unlock(7311002)"))
    stats["seconds"] = round(time.monotonic() - started, 1)
    try:
        from .redis_client import get_redis

        get_redis().set(LAST_RUN_KEY, utcnow().isoformat())
    except Exception:  # noqa: BLE001
        pass
    return stats


def summary(db: Session) -> dict:
    from sqlalchemy import func

    rows = dict(db.execute(select(UserPhoto.source, func.count()).group_by(UserPhoto.source)).all())
    last = db.scalar(select(func.max(UserPhoto.updated_at)))
    out = {"keycloak": rows.get("keycloak", 0), "ad": rows.get("ad", 0),
           "last_update": last.isoformat() if last else None, "last_error": None, "last_run": None}
    try:
        from .redis_client import get_redis

        r = get_redis()
        out["last_error"], out["last_run"] = r.get(LAST_ERROR_KEY), r.get(LAST_RUN_KEY)
    except Exception:  # noqa: BLE001
        pass
    return out
