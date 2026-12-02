import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


@pytest.fixture(autouse=True)
def env(tmp_path, monkeypatch):
    pg = os.environ.get("TEST_POSTGRES_URL")  # прогон тестов на Postgres, как в проде
    if pg:
        import sqlalchemy as sa

        eng = sa.create_engine(pg)
        with eng.begin() as c:
            c.exec_driver_sql("DROP SCHEMA public CASCADE; CREATE SCHEMA public")
        eng.dispose()
    monkeypatch.setenv("DATABASE_URL", pg or f"sqlite:///{tmp_path}/hub.db")
    monkeypatch.setenv("PUBLIC_URL", "https://hub.test")
    monkeypatch.setenv("COOKIE_SECURE", "false")
    monkeypatch.setenv("LDAP_DOMAIN", "CORP")
    monkeypatch.setenv("OIDC_ISSUER", "https://kc.test/realms/corp")
    monkeypatch.setenv("LLM_BASE_URL", "https://llm.test/v1")
    monkeypatch.setenv("LLM_MODELS", '["qwen-coder"]')
    for flag in ("OIDC_ENABLED", "LDAP_ENABLED", "LLM_ENABLED", "PBIRS_ENABLED"):
        monkeypatch.setenv(flag, "true")
    monkeypatch.setenv("HUB_SECRET_KEY", "test-secret-key")
    monkeypatch.setenv("ENV", "test")
    from app.auth import local as localmod

    monkeypatch.setattr(localmod, "ITERATIONS", 1000)  # PBKDF2 600 000 итераций в тестах слишком долго
    from app import db as dbmod
    from app.config import get_settings

    get_settings.cache_clear()
    dbmod.get_engine.cache_clear()
    dbmod._factory.cache_clear()
    import fakeredis

    from app import redis_client

    redis_client.set_redis(fakeredis.FakeRedis(decode_responses=True))
    dbmod.create_all()
    yield
    dbmod.get_engine().dispose()


@pytest.fixture
def db():
    from app.db import session_scope

    s = session_scope()
    yield s
    s.close()


@pytest.fixture
def client():
    from fastapi.testclient import TestClient

    from app.main import create_app

    with TestClient(create_app(), base_url="https://hub.test") as c:
        yield c


@pytest.fixture
def seed(db):
    """Каталог: /Финансы (группа Finance-Analysts), /Продажи (ivanov лично), /Секрет (никто)."""
    from app.auth.directory import DirUser, apply_snapshot
    from app.monitoring.collectors import sync_catalog

    rows = []

    def item(iid, path, typ, principals):
        for pr, role in principals:
            rows.append({"ItemID": iid, "Path": path, "Name": path.rsplit("/", 1)[-1], "Type": typ,
                         "ModifiedDate": None, "UserName": pr, "RoleName": role})

    item("00000000-0000-0000-0000-000000000001", "/Финансы", 1, [("CORP\\Finance-Analysts", "Browser")])
    item("00000000-0000-0000-0000-000000000002", "/Финансы/P&L", 13, [("CORP\\Finance-Analysts", "Browser")])
    item("00000000-0000-0000-0000-000000000003", "/Финансы/Бюджет/План", 13,
         [("CORP\\Finance-Analysts", "Browser")])
    item("00000000-0000-0000-0000-000000000004", "/Продажи/Воронка", 2, [("CORP\\ivanov", "Content Manager")])
    item("00000000-0000-0000-0000-000000000005", "/Секрет/Зарплаты", 13,
         [("BUILTIN\\Administrators", "Content Manager"), ("CORP\\Domain Users", "Browser")])
    sync_catalog(db, rows)
    users = {
        "g-ivanov": DirUser(guid="g-ivanov", dn="CN=Ivanov", sam="ivanov", display_name="Иван Иванов"),
        "g-petrov": DirUser(guid="g-petrov", dn="CN=Petrov", sam="petrov", display_name="Пётр Петров"),
        "g-admin": DirUser(guid="g-admin", dn="CN=Admin", sam="admin1", display_name="Админ"),
        "g-off": DirUser(guid="g-off", dn="CN=Off", sam="off", enabled=False),
    }
    groups = {
        "Finance-Analysts": ("CN=Finance-Analysts", None, "pbirs"),
        "Domain Users": ("CN=Domain Users", None, "pbirs"),
        "PBIRS-Hub-Admins": ("CN=PBIRS-Hub-Admins", None, "prefix"),
    }
    members = {
        "g-ivanov": {"Finance-Analysts", "Domain Users"},
        "g-petrov": {"Domain Users"},
        "g-admin": {"PBIRS-Hub-Admins", "Domain Users"},
    }
    apply_snapshot(db, groups, users, members)
    return users


def login_as(client, guid, sam, method="oidc", mfa=True):
    import time

    from app.auth import sessions
    from app.config import get_settings

    sid = sessions.create({"auth_method": method, "sub": guid, "username": sam, "mfa": mfa, "ad_linked": True,
                           "access_token": "x", "refresh_token": "r", "expires_at": int(time.time()) + 3600,
                           "rechecked": int(time.time())})
    client.cookies.set(get_settings().cookie_name, sid)
    return sid
