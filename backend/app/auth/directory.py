"""Active Directory: вход паролем, зеркало (пользователи, группы, транзитивное членство)."""
from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass, field

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from ..config import get_settings
from ..models import CatalogAcl, DirectoryGroup, DirectoryMembership, DirectoryUser, SyncRun, utcnow

log = logging.getLogger(__name__)

IN_CHAIN = "1.2.840.113556.1.4.1941"  # LDAP_MATCHING_RULE_IN_CHAIN
UAC_DISABLED = 0x2
USER_ATTRS = ["objectGUID", "sAMAccountName", "userPrincipalName", "mail", "displayName", "userAccountControl"]


class AuthFailed(Exception):
    pass


@dataclass
class DirUser:
    guid: str
    dn: str
    sam: str
    upn: str = ""
    mail: str = ""
    display_name: str = ""
    enabled: bool = True
    groups: list[str] = field(default_factory=list)


# ------------------------------------------------------------------ соединения
class DirectoryUnavailable(Exception):
    """Контроллеры недоступны (это не неудача пароля)."""


def server(url: str):
    from ldap3 import Server

    from ..tls import ldap_tls

    s = get_settings()
    return Server(url, use_ssl=url.lower().startswith("ldaps://"), tls=ldap_tls(s.ldap_ca_file),
                  connect_timeout=s.ldap_timeout, get_info="NO_INFO")


def _servers():
    from ldap3 import FIRST, ServerPool

    s = get_settings()
    # active=2, exhaust=60: два круга по контроллерам, недоступный исключается на минуту (не вешаем вход)
    return ServerPool([server(u) for u in s.ldap_servers], FIRST, active=2, exhaust=60)


def users_base() -> str:
    s = get_settings()
    return s.ldap_users_base_dn or s.ldap_base_dn


def groups_base() -> str:
    s = get_settings()
    return s.ldap_groups_base_dn or s.ldap_base_dn


def bind(target, user_dn: str, password: str):
    """Подключиться и войти. None — неверные учётные данные; DirectoryUnavailable — нет связи/TLS."""
    from ldap3 import Connection
    from ldap3.core.exceptions import LDAPBindError, LDAPException

    if not password or not user_dn:  # пустой пароль = анонимный bind, который AD считает успешным
        return None
    s = get_settings()
    conn = Connection(target, user=user_dn, password=password, receive_timeout=s.ldap_timeout,
                      raise_exceptions=False, auto_referrals=False)
    try:
        conn.open()
        if s.ldap_start_tls and not getattr(conn.server, "ssl", False):
            conn.start_tls()
        ok = conn.bind()
    except LDAPBindError:
        return None
    except LDAPException as e:
        raise DirectoryUnavailable(str(e)) from e
    except OSError as e:
        raise DirectoryUnavailable(str(e)) from e
    if ok:
        return conn
    if (conn.result or {}).get("result") == 49:  # invalidCredentials
        return None
    raise DirectoryUnavailable(str((conn.result or {}).get("description") or conn.last_error or "bind failed"))


def _connect(user_dn: str, password: str):
    return bind(_servers(), user_dn, password)


def service_connection():
    s = get_settings()
    conn = _connect(s.ldap_bind_dn, s.ldap_bind_password)
    if conn is None:
        raise DirectoryUnavailable("LDAP: не удалось войти сервисной учёткой (DN или пароль)")
    return conn


def _attr(entry, name: str, default=""):
    v = entry.get("attributes", {}).get(name, default)
    if isinstance(v, list):
        v = v[0] if v else default
    return v if v is not None else default


def _guid(raw) -> str:
    if isinstance(raw, bytes):
        return str(uuid.UUID(bytes_le=raw))
    return str(raw).strip("{}").lower()


def _to_user(entry) -> DirUser:
    uac = int(_attr(entry, "userAccountControl", 0) or 0)
    return DirUser(
        guid=_guid(entry["raw_attributes"]["objectGUID"][0]),
        dn=entry["dn"],
        sam=str(_attr(entry, "sAMAccountName")),
        upn=str(_attr(entry, "userPrincipalName")).lower(),
        mail=str(_attr(entry, "mail")).lower(),
        display_name=str(_attr(entry, "displayName")),
        enabled=not (uac & UAC_DISABLED),
    )


def normalize_login(login: str) -> str:
    login = login.strip()
    if "\\" in login:
        login = login.split("\\", 1)[1]
    return login


# ------------------------------------------------------------------ вход паролем
def find_user(conn, login: str) -> DirUser | None:
    from ldap3.utils.conv import escape_filter_chars

    s = get_settings()
    v = escape_filter_chars(normalize_login(login))
    flt = f"(&{s.ldap_user_filter}(|(sAMAccountName={v})(userPrincipalName={v})))"
    conn.search(users_base(), flt, attributes=USER_ATTRS, size_limit=2)
    entries = [e for e in conn.response if e.get("type") == "searchResEntry"]
    if len(entries) != 1:  # не найден или неоднозначно
        return None
    return _to_user(entries[0])


def groups_of(conn, user_dn: str) -> list[str]:
    """Все группы пользователя (транзитивно) по sAMAccountName."""
    from ldap3.utils.conv import escape_filter_chars

    s = get_settings()
    if s.ldap_nested_strategy == "recursive":
        return sorted(_recursive_groups_of(conn, user_dn))
    flt = f"(&(objectClass=group)(member:{IN_CHAIN}:={escape_filter_chars(user_dn)}))"
    result = conn.extend.standard.paged_search(
        groups_base(), flt, attributes=["sAMAccountName"], paged_size=500, generator=False
    )
    return sorted({str(_attr(e, "sAMAccountName")) for e in result if e.get("type") == "searchResEntry"})


def _read(conn, dn: str, attrs: list[str]) -> dict | None:
    conn.search(dn, "(objectClass=*)", search_scope="BASE", attributes=attrs)
    hits = [e for e in conn.response if e.get("type") == "searchResEntry"]
    return hits[0] if hits else None


def _group_name(entry) -> str:
    return str(_attr(entry, "sAMAccountName") or _attr(entry, "cn"))


def _recursive_groups_of(conn, user_dn: str) -> set[str]:
    """Для не-AD LDAP: обход memberOf вверх с защитой от циклов."""
    seen, names, queue = set(), set(), [user_dn]
    while queue:
        dn = queue.pop()
        e = _read(conn, dn, ["memberOf", "sAMAccountName", "cn", "objectClass"])
        if e is None:
            continue
        for g in e.get("attributes", {}).get("memberOf", []) or []:
            if g.lower() in seen:
                continue
            seen.add(g.lower())
            ge = _read(conn, g, ["sAMAccountName", "cn"])
            if ge is not None:
                names.add(_group_name(ge))
            queue.append(g)
    return names


def _recursive_members(conn, group_dn: str) -> list:
    """Транзитивные участники группы обходом member (циклы не страшны)."""
    s = get_settings()
    seen, users, queue = {group_dn.lower()}, [], [group_dn]
    while queue:
        e = _read(conn, queue.pop(), ["member"])
        if e is None:
            continue
        for m in e.get("attributes", {}).get("member", []) or []:
            if m.lower() in seen:
                continue
            seen.add(m.lower())
            me = _read(conn, m, USER_ATTRS + ["objectClass"])
            if me is None:
                continue
            classes = [c.lower() for c in me.get("attributes", {}).get("objectClass", [])]
            if "group" in classes or "groupofnames" in classes:
                queue.append(m)
            elif "user" in classes or "person" in classes:
                conn.search(m, s.ldap_user_filter, search_scope="BASE", attributes=USER_ATTRS)
                users += [x for x in conn.response if x.get("type") == "searchResEntry"]
    return users


def authenticate(login: str, password: str) -> DirUser:
    """AuthFailed — неверный логин/пароль; DirectoryUnavailable — контроллеры недоступны."""
    if not login or not password or len(password) > 512 or len(login) > 256:
        raise AuthFailed("empty or oversized")
    svc = service_connection()
    try:
        user = find_user(svc, login)
        if user is None or not user.enabled:
            raise AuthFailed("not found or disabled")
        conn = _connect(user.dn, password)
        if conn is None:
            raise AuthFailed("invalid password")
        conn.unbind()
        user.groups = groups_of(svc, user.dn)
        return user
    finally:
        svc.unbind()


def recheck_user(guid: str) -> bool | None:
    """Живая проверка: True — включён, False — отключён/удалён, None — AD недоступен."""
    try:
        svc = service_connection()
    except Exception:  # noqa: BLE001
        return None
    try:
        raw = uuid.UUID(guid).bytes_le
        escaped = "".join(f"\\{b:02x}" for b in raw)
        svc.search(users_base(), f"(objectGUID={escaped})", attributes=["userAccountControl"])
        entries = [e for e in svc.response if e.get("type") == "searchResEntry"]
        if not entries:
            return False
        return not (int(_attr(entries[0], "userAccountControl", 0) or 0) & UAC_DISABLED)
    finally:
        svc.unbind()


# ------------------------------------------------------------------ зеркало
def upsert_user(db: Session, u: DirUser, groups: list[str] | None = None) -> None:
    rec = db.get(DirectoryUser, u.guid) or DirectoryUser(guid=u.guid)
    rec.dn, rec.sam, rec.upn, rec.mail = u.dn, u.sam, u.upn, u.mail
    rec.display_name, rec.enabled, rec.synced_at = u.display_name, u.enabled, utcnow()
    db.merge(rec)
    if groups is not None:
        db.execute(delete(DirectoryMembership).where(DirectoryMembership.user_guid == u.guid))
        for g in sorted(set(groups)):
            db.add(DirectoryMembership(user_guid=u.guid, group_name=g))


def pbirs_group_names(db: Session) -> set[str]:
    """Группы домена, которые встречаются в правах PBIRS (CORP\\Group → Group)."""
    s = get_settings()
    prefix = s.ldap_domain.lower() + "\\"
    names = set()
    for (p,) in db.execute(select(CatalogAcl.principal).distinct()):
        if p.startswith(prefix):
            names.add(p[len(prefix):])
    return names


def full_sync(db: Session) -> dict:
    """Полный синк зеркала: группы с префиксом + группы из прав PBIRS, транзитивные участники."""
    from ldap3.utils.conv import escape_filter_chars

    s = get_settings()
    run = SyncRun(kind="ad")
    db.add(run)
    db.commit()
    svc = service_connection()
    try:
        wanted: dict[str, tuple[str, str | None, str]] = {}
        for e in svc.extend.standard.paged_search(
            groups_base(), platform_group_filter(), attributes=["sAMAccountName", "objectGUID"], paged_size=500,
            generator=True
        ):
            if e.get("type") == "searchResEntry":
                wanted[str(_attr(e, "sAMAccountName"))] = (e["dn"], _guid(e["raw_attributes"]["objectGUID"][0]), "prefix")

        # группы из прав PBIRS (это может быть что угодно: CORP\Finance-Analysts)
        for name in pbirs_group_names(db) - {n.lower() for n in wanted}:
            svc.search(
                groups_base(),
                f"(&(objectClass=group)(sAMAccountName={escape_filter_chars(name)}))",
                attributes=["sAMAccountName", "objectGUID"],
                size_limit=2,
            )
            hits = [e for e in svc.response if e.get("type") == "searchResEntry"]
            if len(hits) == 1:
                wanted[str(_attr(hits[0], "sAMAccountName"))] = (
                    hits[0]["dn"], _guid(hits[0]["raw_attributes"]["objectGUID"][0]), "pbirs")

        users: dict[str, DirUser] = {}
        members: dict[str, set[str]] = {}
        for gname, (gdn, _, _) in wanted.items():
            if s.ldap_nested_strategy == "recursive":
                found = _recursive_members(svc, gdn)
            else:
                uflt = f"(&{s.ldap_user_filter}(memberOf:{IN_CHAIN}:={escape_filter_chars(gdn)}))"
                found = svc.extend.standard.paged_search(users_base(), uflt, attributes=USER_ATTRS, paged_size=500,
                                                         generator=True)
            for e in found:
                if e.get("type") != "searchResEntry":
                    continue
                u = _to_user(e)
                users[u.guid] = u
                members.setdefault(u.guid, set()).add(gname)
        if s.ldap_sync_all_users:  # все включённые — для поиска коллег при выдаче доступа
            aflt = f"(&{s.ldap_user_filter}(!(userAccountControl:1.2.840.113556.1.4.803:=2)))"
            for e in svc.extend.standard.paged_search(users_base(), aflt, attributes=USER_ATTRS, paged_size=500,
                                                      generator=True):
                if e.get("type") == "searchResEntry":
                    u = _to_user(e)
                    users.setdefault(u.guid, u)
        stats = apply_snapshot(db, wanted, users, members)
        run.ok, run.stats = True, stats
        return stats
    except Exception as e:  # noqa: BLE001
        run.error = str(e)[:2000]
        raise
    finally:
        run.finished_at = utcnow()
        db.merge(run)
        db.commit()
        svc.unbind()


def platform_group_filter() -> str:
    from ldap3.utils.conv import escape_filter_chars

    s = get_settings()
    return s.ldap_group_filter or f"(&(objectClass=group)(sAMAccountName={escape_filter_chars(s.ldap_group_prefix)}*))"


def apply_snapshot(
    db: Session,
    groups: dict[str, tuple[str, str | None, str]],
    users: dict[str, DirUser],
    members: dict[str, set[str]],
) -> dict:
    """Применить снимок AD одной транзакцией. Отдельно от LDAP, чтобы тестировать."""
    now = utcnow()
    before = db.scalar(select(func.count()).select_from(DirectoryMembership)) or 0
    db.execute(delete(DirectoryGroup))
    for name, (dn, guid, source) in groups.items():
        db.add(DirectoryGroup(name=name, dn=dn, guid=guid, source=source, synced_at=now))
    db.execute(delete(DirectoryMembership))
    for u in users.values():
        upsert_user(db, u)
    db.flush()
    for guid, gs in members.items():
        for g in gs:
            db.add(DirectoryMembership(user_guid=guid, group_name=g))
    db.commit()
    after = db.scalar(select(func.count()).select_from(DirectoryMembership)) or 0
    return {"groups": len(groups), "users": len(users), "memberships": after, "delta": after - before}


def lookup(db: Session, value: str) -> DirectoryUser | None:
    """Сопоставить claim из токена с записью зеркала. Неоднозначность = нет сопоставления."""
    s = get_settings()
    value = (value or "").strip()
    if not value:
        return None
    col = {
        "sAMAccountName": DirectoryUser.sam,
        "userPrincipalName": DirectoryUser.upn,
        "mail": DirectoryUser.mail,
        "objectGUID": DirectoryUser.guid,
    }[s.ldap_match_attribute]
    if s.ldap_match_attribute == "sAMAccountName":
        value = normalize_login(value)
    rows = db.scalars(select(DirectoryUser).where(func.lower(col) == value.lower()).limit(2)).all()
    return rows[0] if len(rows) == 1 else None


def lookup_sam(db: Session, login: str) -> DirectoryUser | None:
    rows = db.scalars(select(DirectoryUser).where(func.lower(DirectoryUser.sam) == normalize_login(login).lower())
                      .limit(2)).all()
    return rows[0] if len(rows) == 1 and rows[0].enabled else None


def user_groups(db: Session, guid: str) -> list[str]:
    return sorted(db.scalars(select(DirectoryMembership.group_name).where(DirectoryMembership.user_guid == guid)))
