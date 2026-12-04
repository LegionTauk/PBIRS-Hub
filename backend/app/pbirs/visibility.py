"""Какие элементы каталога видит пользователь: права в PBIRS ∩ выдача в хабе ∩ область выдачи."""
from __future__ import annotations

from collections.abc import Iterator

from sqlalchemy import and_, false, or_, select
from sqlalchemy.orm import Session

from ..auth.principal import Principal
from ..config import get_settings
from ..models import CatalogAcl, CatalogItem
from ..redis_client import get_json, set_json
from .servers import DEFAULT

CACHE_TTL = 60


class Visible:
    """Что видно пользователю на каждом сервере: {сервер: множество путей | None — все пути сервера}.

    Пути на разных серверах могут совпадать (/Финансы/P&L есть и в головном офисе, и в филиале), поэтому права
    проверяются парой (сервер, путь)."""

    def __init__(self, by_server: dict[str, set[str] | None] | None = None):
        self.by_server: dict[str, set[str] | None] = by_server or {}

    @classmethod
    def of(cls, server: str, *paths: str) -> "Visible":
        return cls({server: set(paths)})

    def allows(self, server: str, path: str) -> bool:
        if server not in self.by_server:
            return False
        paths = self.by_server[server]
        return paths is None or path in paths

    def __contains__(self, path: str) -> bool:  # путь на любом сервере
        return any(v is None or path in v for v in self.by_server.values())

    def __bool__(self) -> bool:
        return any(v is None or v for v in self.by_server.values())

    def __len__(self) -> int:
        return sum(len(v) for v in self.by_server.values() if v is not None)

    def __iter__(self) -> Iterator[str]:
        """Подписи для админки: путь основного сервера как есть, остальных — «сервер:путь»."""
        for sid, paths in self.by_server.items():
            for path in sorted(paths or ()):
                yield path if sid == DEFAULT else f"{sid}:{path}"

    def __eq__(self, other) -> bool:
        if isinstance(other, Visible):
            return self.by_server == other.by_server
        if isinstance(other, (set, frozenset)):  # совместимость: множество путей основного сервера
            return set(self.by_server) <= {DEFAULT} and set(self.by_server.get(DEFAULT) or set()) == other
        return NotImplemented

    def __repr__(self) -> str:
        return f"Visible({self.by_server!r})"


def restrict(vis: "Visible | set[str] | None", server: str | None) -> "Visible | set[str] | None":
    """Сузить видимость до одного сервера (фильтр «Сервер» в интерфейсе). Пустой server — все серверы."""
    if not server:
        return vis
    if vis is None:
        return Visible({server: None})
    if isinstance(vis, Visible):
        return Visible({server: vis.by_server.get(server, set())}) if server in vis.by_server else Visible({server: set()})
    return Visible({server: set(vis)})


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


def visible_paths(db: Session, p: Principal) -> Visible | None:
    """None = видит всё (администратор, аудитор). Пустой Visible = ничего."""
    if p.sees_everything:
        return None
    if not p.is_analyst:
        return Visible()
    key = f"vis:{p.sub}"
    cached = get_json(key)
    if isinstance(cached, dict):
        return Visible({sid: set(paths) for sid, paths in cached.items()})
    names = sorted(pbirs_names(p))
    rows = db.execute(
        select(CatalogItem.server, CatalogItem.path)
        .join(CatalogAcl, and_(CatalogAcl.server == CatalogItem.server, CatalogAcl.item_id == CatalogItem.item_id))
        .where(CatalogAcl.principal.in_(names)).distinct()
    ).all()
    unrestricted = any(not sc for sc in p.grant_scopes)
    result: dict[str, set[str]] = {}
    for sid, path in rows:
        if unrestricted or any(in_scope(path, sc) for sc in p.grant_scopes):
            result.setdefault(sid, set()).add(path)
    set_json(key, {sid: sorted(v) for sid, v in result.items()}, ttl=CACHE_TTL)
    return Visible(result)


def filter_column(stmt, column, paths: "Visible | set[str] | None"):
    """Добавить фильтр по пути (и серверу) к запросу SQLAlchemy. Столбец server берётся из той же таблицы."""
    if paths is None:
        return stmt
    if isinstance(paths, Visible):
        server_col = column.table.c.get("server") if hasattr(column, "table") else None
        conds = []
        for sid, ps in sorted(paths.by_server.items()):
            if ps is not None and not ps:
                continue
            path_cond = None if ps is None else column.in_(sorted(ps))
            if server_col is None:
                if path_cond is not None:
                    conds.append(path_cond)
            elif path_cond is None:
                conds.append(server_col == sid)
            else:
                conds.append(and_(server_col == sid, path_cond))
        if not conds:
            return stmt.where(false())
        return stmt.where(or_(*conds))
    if not paths:  # ничего не видно; не "\x00": Postgres не принимает NUL в строках (DataError → 500)
        return stmt.where(false())
    return stmt.where(column.in_(sorted(paths)))
