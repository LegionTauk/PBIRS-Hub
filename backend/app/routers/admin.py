"""Админка: выдача доступа аналитикам, агенты, именные администраторы, синк, аудит."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from ..audit import audit
from ..auth import directory, tokens
from ..auth.deps import enrich, require_admin, require_auditor
from ..auth.principal import Principal
from ..db import get_db
from ..models import (AccessGrant, ApiToken, AuditLog, CatalogItem, DirectoryGroup, DirectoryUser, LlmUsage,
                      LocalAdmin, SyncRun)
from ..monitoring import collectors
from ..pbirs import servers
from ..pbirs.visibility import visible_paths
from ..redis_client import get_redis

router = APIRouter(prefix="/api/admin", tags=["admin"])


def _dt(v):
    return v.isoformat() if v else None


def _flush_visibility() -> None:
    r = get_redis()
    for k in r.scan_iter("vis:*"):
        r.delete(k)


# ------------------------------------------------------------------ каталог AD и папки (для выбора)
@router.get("/directory/search")
def directory_search(q: str = Query(min_length=2), _: Principal = Depends(require_admin),
                     db: Session = Depends(get_db)):
    like = f"%{q.lower()}%"
    users = db.scalars(select(DirectoryUser).where(or_(
        func.lower(DirectoryUser.sam).like(like), func.lower(DirectoryUser.display_name).like(like),
        func.lower(DirectoryUser.mail).like(like))).limit(20)).all()
    groups = db.scalars(select(DirectoryGroup).where(func.lower(DirectoryGroup.name).like(like)).limit(20)).all()
    return {
        "users": [{"principal": f"user:{u.guid}", "label": f"{u.display_name or u.sam} ({u.sam})",
                   "enabled": u.enabled} for u in users],
        "groups": [{"principal": f"group:{g.name.lower()}", "label": g.name, "source": g.source} for g in groups],
    }


@router.get("/folders")
def folders(q: str = "", _: Principal = Depends(require_admin), db: Session = Depends(get_db)):
    stmt = select(CatalogItem.path).where(CatalogItem.type == "Folder")
    if q:
        stmt = stmt.where(func.lower(CatalogItem.path).contains(q.lower()))
    return {"items": db.scalars(stmt.order_by(CatalogItem.path).limit(200)).all()}


# ------------------------------------------------------------------ выдачи доступа
class GrantIn(BaseModel):
    principal: str = Field(pattern=r"^(user|group):.{1,256}$")
    principal_label: str = ""
    scope_paths: list[str] = Field(default_factory=list, max_length=100)
    toolkit: bool = True
    note: str = Field(default="", max_length=2000)


def _grant(g: AccessGrant) -> dict:
    return {"id": g.id, "principal": g.principal, "label": g.principal_label, "scope_paths": g.scope_paths,
            "toolkit": g.toolkit, "note": g.note, "created_by": g.created_by, "created_at": _dt(g.created_at)}


@router.get("/grants")
def list_grants(_: Principal = Depends(require_auditor), db: Session = Depends(get_db)):
    return {"items": [_grant(g) for g in db.scalars(select(AccessGrant).order_by(AccessGrant.principal_label))]}


@router.post("/grants")
def create_grant(body: GrantIn, p: Principal = Depends(require_admin), db: Session = Depends(get_db)):
    principal = body.principal if body.principal.startswith("user:") else body.principal.lower()
    scopes = sorted({"/" + s.strip().strip("/") for s in body.scope_paths if s.strip()})
    g = AccessGrant(principal=principal, principal_label=body.principal_label or principal, scope_paths=scopes,
                    toolkit=body.toolkit, note=body.note, created_by=p.username)
    db.add(g)
    db.commit()
    audit(db, p.username, "grant.create", principal, scopes=scopes, toolkit=body.toolkit, note=body.note)
    _flush_visibility()
    return _grant(g)


@router.put("/grants/{grant_id}")
def update_grant(grant_id: int, body: GrantIn, p: Principal = Depends(require_admin), db: Session = Depends(get_db)):
    g = db.get(AccessGrant, grant_id)
    if g is None:
        raise HTTPException(404)
    before = _grant(g)
    g.scope_paths = sorted({"/" + s.strip().strip("/") for s in body.scope_paths if s.strip()})
    g.toolkit, g.note = body.toolkit, body.note
    db.commit()
    audit(db, p.username, "grant.update", g.principal, before=before, after=_grant(g))
    _flush_visibility()
    return _grant(g)


@router.delete("/grants/{grant_id}")
def delete_grant(grant_id: int, p: Principal = Depends(require_admin), db: Session = Depends(get_db)):
    g = db.get(AccessGrant, grant_id)
    if g is None:
        raise HTTPException(404)
    audit(db, p.username, "grant.delete", g.principal, grant=_grant(g))
    db.delete(g)
    db.commit()
    _flush_visibility()
    return {"ok": True}


@router.get("/preview")
def preview(user_guid: str, _: Principal = Depends(require_admin), db: Session = Depends(get_db)):
    """Что увидит конкретный сотрудник: проверка выдачи до того, как он войдёт."""
    u = db.get(DirectoryUser, user_guid)
    if u is None:
        raise HTTPException(404, "user is not in the AD mirror")
    target = enrich(db, Principal(sub=u.guid, username=u.sam, display_name=u.display_name, ad_linked=True,
                                  mfa=True, groups=directory.user_groups(db, u.guid)))
    get_redis().delete(f"vis:{u.guid}")
    vis = visible_paths(db, target)
    return {"user": u.sam, "roles": target.to_public()["roles"], "groups": target.groups,
            "sees_everything": vis is None, "visible_count": None if vis is None else len(vis),
            "sample": None if vis is None else sorted(vis)[:50]}


# ------------------------------------------------------------------ агенты
class AgentIn(BaseModel):
    host: str = Field(min_length=1, max_length=256)
    days: int | None = Field(default=365, ge=1, le=3650)
    server: str = Field(default="default", max_length=32)  # сервер PBIRS, на котором стоит агент


@router.get("/agents")
def list_agents(_: Principal = Depends(require_auditor), db: Session = Depends(get_db)):
    rows = db.scalars(select(ApiToken).where(ApiToken.kind == "agent").order_by(ApiToken.created_at.desc()))
    return {"items": [{"id": t.id, "host": t.host, "server": t.server, "prefix": t.prefix, "revoked": t.revoked,
                       "expires_at": _dt(t.expires_at), "last_used_at": _dt(t.last_used_at)} for t in rows]}


@router.post("/agents")
def create_agent(body: AgentIn, p: Principal = Depends(require_admin), db: Session = Depends(get_db)):
    if servers.get(db, body.server or servers.DEFAULT) is None:
        raise HTTPException(400, "Нет такого сервера PBIRS")
    token, rec = tokens.issue(db, "agent", f"agent {body.host}", owner_sub=p.sub, owner_name=p.username,
                              host=body.host, days=body.days)
    rec.server = body.server or servers.DEFAULT
    db.commit()
    audit(db, p.username, "agent.create", body.host, server=rec.server)
    return {"id": rec.id, "host": rec.host, "server": rec.server, "token": token}  # показывается один раз


@router.delete("/agents/{token_id}")
def revoke_agent(token_id: int, p: Principal = Depends(require_admin), db: Session = Depends(get_db)):
    t = db.get(ApiToken, token_id)
    if t is None or t.kind != "agent":
        raise HTTPException(404)
    t.revoked = True
    db.commit()
    audit(db, p.username, "agent.revoke", t.host)
    return {"ok": True}


# ------------------------------------------------------------------ именные администраторы
class LocalAdminIn(BaseModel):
    user_guid: str


@router.get("/local-admins")
def list_local_admins(_: Principal = Depends(require_auditor), db: Session = Depends(get_db)):
    return {"items": [{"user_guid": a.user_guid, "username": a.username, "added_by": a.added_by,
                       "added_at": _dt(a.added_at)} for a in db.scalars(select(LocalAdmin))]}


@router.post("/local-admins")
def add_local_admin(body: LocalAdminIn, p: Principal = Depends(require_admin), db: Session = Depends(get_db)):
    u = db.get(DirectoryUser, body.user_guid)
    if u is None:
        raise HTTPException(404, "user is not in the AD mirror")
    db.merge(LocalAdmin(user_guid=u.guid, username=u.sam, added_by=p.username))
    db.commit()
    audit(db, p.username, "admin.add", u.sam)
    return {"ok": True}


@router.delete("/local-admins/{user_guid}")
def remove_local_admin(user_guid: str, p: Principal = Depends(require_admin), db: Session = Depends(get_db)):
    a = db.get(LocalAdmin, user_guid)
    if a is None:
        raise HTTPException(404)
    if user_guid == p.sub:
        raise HTTPException(409, "нельзя снять права администратора с самого себя")
    db.delete(a)
    db.commit()
    audit(db, p.username, "admin.remove", a.username)
    return {"ok": True}


# ------------------------------------------------------------------ синк, аудит, LLM
@router.post("/sync/{kind}")
def sync_now(kind: str, p: Principal = Depends(require_admin), db: Session = Depends(get_db)):
    if kind == "ad":
        res = collectors.run_collector(db, "ad_sync", lambda: directory.full_sync(db))
    elif kind == "catalog":
        res = collectors.run_collector(db, "catalog", lambda: collectors.sync_catalog_auto(db))
    else:
        raise HTTPException(404)
    audit(db, p.username, f"sync.{kind}", result=res)
    return res


@router.get("/sync-runs")
def sync_runs(_: Principal = Depends(require_auditor), db: Session = Depends(get_db)):
    rows = db.scalars(select(SyncRun).order_by(SyncRun.started_at.desc()).limit(50))
    return {"items": [{"kind": r.kind, "started_at": _dt(r.started_at), "finished_at": _dt(r.finished_at),
                       "ok": r.ok, "stats": r.stats, "error": r.error} for r in rows]}


@router.get("/audit")
def audit_log(action: str = "", limit: int = Query(200, le=2000), _: Principal = Depends(require_auditor),
              db: Session = Depends(get_db)):
    q = select(AuditLog)
    if action:
        q = q.where(AuditLog.action.startswith(action))
    return {"items": [{"ts": _dt(a.ts), "actor": a.actor, "action": a.action, "target": a.target,
                       "details": a.details, "ip": a.ip}
                      for a in db.scalars(q.order_by(AuditLog.ts.desc()).limit(limit))]}


@router.get("/audit/verify")
def audit_verify(_: Principal = Depends(require_auditor), db: Session = Depends(get_db)):
    from ..audit import verify_chain

    return verify_chain(db)


@router.get("/audit.csv")
def audit_csv(action: str = "", days: int = Query(30, ge=1, le=3650), _: Principal = Depends(require_auditor),
              db: Session = Depends(get_db)):
    from datetime import timedelta

    from fastapi.responses import Response

    from ..audit import to_csv
    from ..models import utcnow

    q = select(AuditLog).where(AuditLog.ts >= utcnow() - timedelta(days=days))
    if action:
        q = q.where(AuditLog.action.startswith(action))
    body = "\ufeff" + to_csv(db.scalars(q.order_by(AuditLog.id)))
    return Response(body, media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": 'attachment; filename="pbirs-hub-audit.csv"'})


@router.get("/llm-usage")
def llm_usage(days: int = Query(30, le=365), _: Principal = Depends(require_auditor), db: Session = Depends(get_db)):
    from datetime import timedelta

    from ..models import utcnow

    rows = db.execute(select(LlmUsage.user, LlmUsage.model, func.count(), func.sum(LlmUsage.prompt_tokens),
                             func.sum(LlmUsage.completion_tokens))
                      .where(LlmUsage.ts >= utcnow() - timedelta(days=days))
                      .group_by(LlmUsage.user, LlmUsage.model).order_by(func.count().desc())).all()
    return {"items": [{"user": u, "model": m, "requests": n, "prompt_tokens": int(pt or 0),
                       "completion_tokens": int(ct or 0)} for u, m, n, pt, ct in rows]}


# ------------------------------------------------------------------ место на диске
@router.get("/storage")
def storage_usage(_: Principal = Depends(require_auditor), db: Session = Depends(get_db)):
    from .. import storage

    return storage.usage(db)


class PurgeIn(BaseModel):
    kinds: list[str] = Field(min_length=1, max_length=10)
    older_than_days: int = Field(ge=0, le=3650)
    vacuum: str = Field(default="analyze", pattern="^(|analyze|full)$")
    reason: str = Field(min_length=5, max_length=500)


@router.post("/storage/purge")
def storage_purge(body: PurgeIn, p: Principal = Depends(require_admin), db: Session = Depends(get_db)):
    """Принудительная очистка истории старше N дней (журнал аудита не затрагивается)."""
    from .. import storage

    try:
        res = storage.purge(db, body.kinds, body.older_than_days, body.vacuum)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    audit(db, p.username, "storage.purge", ",".join(body.kinds), older_than_days=body.older_than_days,
          vacuum=body.vacuum, reason=body.reason, deleted=res["deleted"])
    return res


@router.get("/sql-setup")
def sql_setup(_: Principal = Depends(require_auditor)):
    """Скрипт прав только на чтение для базы ReportServer, с логином и базой из текущей строки подключения."""
    import re
    from pathlib import Path

    from ..config import get_settings

    dsn = get_settings().pbirs_sql_dsn
    uid = (re.search(r"(?i)(?:^|;)\s*uid\s*=\s*([^;]+)", dsn) or [None, ""])[1].strip()
    dbname = (re.search(r"(?i)(?:^|;)\s*database\s*=\s*([^;]+)", dsn) or [None, ""])[1].strip()
    text = (Path(__file__).resolve().parent.parent / "resources" / "reportserver-readonly.sql").read_text("utf-8")
    if uid and re.fullmatch(r"[\w.$-]{1,128}", uid):
        text = text.replace("pbirs_hub_ro", uid)
    if dbname and dbname != "ReportServer" and re.fullmatch(r"[\w.$-]{1,128}", dbname):
        text = text.replace("[ReportServer]", f"[{dbname}]")
    from ..pbirs.catalogdb import server_of

    host, port, instance = server_of(dsn)
    return {"script": text, "login": uid or "pbirs_hub_ro", "database": dbname or "ReportServer",
            "server": host, "port": port, "instance": instance}


# ------------------------------------------------------------------ серверы PBIRS
class ServerIn(BaseModel):
    id: str = Field(default="", max_length=32)
    name: str = Field(min_length=1, max_length=128)
    url: str = Field(min_length=1, max_length=512)
    auth: str = "kerberos"
    username: str = Field(default="", max_length=256)
    password: str | None = None  # None или маска — оставить сохранённый
    sql_dsn: str | None = None
    enabled: bool = True


def _server_values(body: ServerIn, old: servers.ServerConfig | None) -> servers.ServerConfig:
    from urllib.parse import urlsplit

    from ..settings_store import MASK

    url = body.url.strip().rstrip("/")
    u = urlsplit(url)
    if u.scheme not in ("http", "https") or not u.hostname:
        raise HTTPException(400, "Адрес PBIRS: нужен адрес вида https://имя (без /reports)")
    if url.lower().endswith("/reports"):
        url = url[: -len("/reports")]
    if body.auth not in servers.AUTH:
        raise HTTPException(400, "Аутентификация: kerberos, ntlm или none")
    keep = lambda v: v is None or v == MASK  # noqa: E731
    cfg = servers.ServerConfig(id=body.id, name=body.name.strip(), url=url, auth=body.auth,
                               username=body.username.strip(), enabled=body.enabled)
    return servers.with_secrets(cfg, password=(old.password if old else "") if keep(body.password) else body.password,
                                sql_dsn=(old.sql_dsn if old else "") if keep(body.sql_dsn) else body.sql_dsn.strip())


def _save_server(db: Session, cfg: servers.ServerConfig, actor: str, create: bool) -> None:
    from ..models import PbirsServer, utcnow
    from ..settings_store import _encrypt

    row = db.get(PbirsServer, cfg.id)
    if create:
        if row is not None or cfg.id == servers.DEFAULT:
            raise HTTPException(409, "Сервер с таким id уже есть")
        row = PbirsServer(id=cfg.id, created_by=actor)
        db.add(row)
    row.name, row.url, row.auth, row.username, row.enabled = cfg.name, cfg.url, cfg.auth, cfg.username, cfg.enabled
    row.secrets = _encrypt({"password": cfg.password, "sql_dsn": cfg.sql_dsn})
    row.updated_at = utcnow()
    db.commit()


@router.get("/servers")
def list_servers(_: Principal = Depends(require_auditor), db: Session = Depends(get_db)):
    """Все серверы PBIRS: основной (из настроек) и дополнительные. Секреты не отдаются."""
    return {"items": [c.public() for c in servers.all_configs(db)]}


@router.post("/servers")
def create_server(body: ServerIn, p: Principal = Depends(require_admin), db: Session = Depends(get_db)):
    sid = body.id.strip().lower()
    if not servers.ID_RE.match(sid) or sid == servers.DEFAULT:
        raise HTTPException(400, "id: латиница, цифры и дефис, до 32 символов, например branch-spb")
    cfg = _server_values(body.model_copy(update={"id": sid}), None)
    _save_server(db, cfg, p.username, create=True)
    audit(db, p.username, "server.create", sid, **{k: v for k, v in cfg.public().items() if k != "id"})
    return cfg.public()


@router.put("/servers/{sid}")
def update_server(sid: str, body: ServerIn, p: Principal = Depends(require_admin), db: Session = Depends(get_db)):
    if sid == servers.DEFAULT:
        raise HTTPException(400, "Основной сервер настраивается в «Настройки → Power BI Report Server»")
    old = servers.get(db, sid)
    if old is None:
        raise HTTPException(404)
    cfg = _server_values(body.model_copy(update={"id": sid}), old)
    _save_server(db, cfg, p.username, create=False)
    audit(db, p.username, "server.update", sid, **{k: v for k, v in cfg.public().items() if k != "id"})
    return cfg.public()


class ServerDeleteIn(BaseModel):
    purge: bool = False  # удалить и собранные данные сервера
    reason: str = Field(default="", max_length=500)


@router.post("/servers/{sid}/delete")
def delete_server(sid: str, body: ServerDeleteIn, p: Principal = Depends(require_admin),
                  db: Session = Depends(get_db)):
    from sqlalchemy import delete

    from ..models import (Alert, CatalogAcl, CollectorState, Execution, HostMetric, LogEvent, PbirsServer, Probe,
                          RefreshPlan, RefreshRun, ServiceState, Subscription)

    if sid == servers.DEFAULT:
        raise HTTPException(400, "Основной сервер нельзя удалить; его сбор выключается в настройках")
    row = db.get(PbirsServer, sid)
    if row is None and not body.purge:
        raise HTTPException(404)
    deleted = 0
    if row is not None:
        db.delete(row)
    if body.purge:
        for model in (Execution, RefreshRun, RefreshPlan, Subscription, Probe, HostMetric, ServiceState, LogEvent,
                      Alert, CatalogAcl, CatalogItem):
            deleted += db.execute(delete(model).where(model.server == sid)).rowcount or 0
        for st in db.scalars(select(CollectorState).where(CollectorState.name.like(f"%@{sid}"))):
            db.delete(st)
    for t in db.scalars(select(ApiToken).where(ApiToken.kind == "agent", ApiToken.server == sid)):
        t.revoked = True  # агенты удалённого сервера больше не принимаются
    db.commit()
    _flush_visibility()
    audit(db, p.username, "server.delete", sid, purge=body.purge, deleted=deleted, reason=body.reason)
    return {"ok": True, "deleted": deleted}


class ServerTestIn(ServerIn):
    kind: str = "pbirs"  # pbirs | sql


@router.post("/servers/test")
def test_server(body: ServerTestIn, p: Principal = Depends(require_admin), db: Session = Depends(get_db)):
    """Проверка подключения к серверу с несохранёнными значениями формы (как «Проверить» в настройках)."""
    from .. import checks

    if body.kind not in ("pbirs", "sql"):
        raise HTTPException(400, "kind: pbirs или sql")
    sid = body.id.strip().lower()
    old = servers.get(db, sid) if sid else None
    cfg = _server_values(body, old)
    if body.kind == "sql" and not cfg.sql_dsn:
        return {"ok": False, "steps": [{"step": "Строка подключения", "ok": False, "warn": False, "ms": 0,
                                        "detail": "не задана: каталог и права будут читаться через REST API, "
                                                  "журнала просмотров не будет"}]}
    res = checks.run(body.kind, server=cfg)
    audit(db, p.username, "server.test", sid or cfg.url, kind=body.kind, ok=res["ok"])
    return res
