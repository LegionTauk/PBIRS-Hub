"""Какие элементы каталога видит пользователь: права в PBIRS ∩ выдача в хабе ∩ область выдачи."""
from __future__ import annotations

from sqlalchemy import false, select
from sqlalchemy.orm import Session

from ..auth.principal import Principal
from ..config import get_settings
from ..models import CatalogAcl, CatalogItem
from ..redis_client import get_json, set_json

CACHE_TTL = 60


def pbirs_names(p: Principal) -> set[str]:
    """Как пользователь и его группы записаны в PBIRS: CORP\\login, CORP\\Group (нижний регистр)."""
    s = get_settings()
    dom = s.ldap_domain.lower()
    ignored_groups = {g.lower() for g in s.pbirs_ignore_group_names}
    names = {f"{dom}\\{p.username.lower()}"}
    names |= {f"{dom}\\{g.lower()}" for g in p.groups if g.lower() not in ignored_groups}
    return names - {x.lower() for x in s.pbirs_ignore_principals}


def in_scope(path: str, scope: list[str]) -> bool:
    if not scope:
        return True
    for sp in scope:
        sp = "/" + sp.strip().strip("/")
        if sp == "/" or path == sp or path.startswith(sp + "/"):
            return True
    return False


def visible_paths(db: Session, p: Principal) -> set[str] | None:
    """None = видит всё (администратор, аудитор). Пустое множество = ничего."""
    if p.sees_everything:
        return None
    if not p.is_analyst:
        return set()
    key = f"vis:{p.sub}"
    cached = get_json(key)
    if cached is not None:
        return set(cached)
    names = sorted(pbirs_names(p))
    rows = db.execute(
        select(CatalogItem.path).join(CatalogAcl, CatalogAcl.item_id == CatalogItem.item_id)
        .where(CatalogAcl.principal.in_(names)).distinct()
    ).scalars().all()
    unrestricted = any(not sc for sc in p.grant_scopes)
    result = {path for path in rows if unrestricted or any(in_scope(path, sc) for sc in p.grant_scopes)}
    set_json(key, sorted(result), ttl=CACHE_TTL)
    return result


def filter_column(stmt, column, paths: set[str] | None):
    """Добавить фильтр по пути к запросу SQLAlchemy."""
    if paths is None:
        return stmt
    if not paths:  # ничего не видно; не "\x00": Postgres не принимает NUL в строках (DataError → 500)
        return stmt.where(false())
    return stmt.where(column.in_(sorted(paths)))
