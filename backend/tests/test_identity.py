"""Первый вход, локальные учётки, настройки «Вход и каталог», сертификаты УЦ, фото, аудит."""
import base64
import datetime as dt

import pytest

from tests.conftest import login_as

TEMP = "Temp-Passw0rd-1"
NEW = "N3w-Strong-Passw0rd"


def _csrf(client) -> str:
    return client.get("/auth/csrf").json()["csrf"]


def _bootstrap(db, password=TEMP):
    from app.auth import local

    return local.bootstrap(db, "admin", "Админ", password)


def _login(client, username="admin", password=TEMP, method="local"):
    return client.post("/auth/login/password",
                       json={"username": username, "password": password, "csrf": _csrf(client), "method": method})


def admin(client, db):
    """Локальный администратор, прошедший первый вход."""
    _bootstrap(db)
    r = _login(client)
    tok = r.json()["change_token"]
    r = client.post("/auth/password/initial", json={"change_token": tok, "current_password": TEMP,
                                                    "new_password": NEW, "csrf": _csrf(client)})
    assert r.status_code == 200, r.text
    return client


def _save(client, values, reason="настройка стенда", force=False):
    return client.put("/api/admin/settings", json={"values": values, "reason": reason, "force": force})


@pytest.fixture
def no_live_checks(monkeypatch):
    from app import checks

    def ok(st, **kw):
        st.add("подмена", True)

    for k in list(checks.TESTS):
        monkeypatch.setitem(checks.TESTS, k, ok)


# ------------------------------------------------------------------ 8а. первый запуск и локальные учётки
def test_bootstrap_once(db):
    assert _bootstrap(db, "") is not None  # пароль сгенерирован и возвращён (печатается один раз)
    assert _bootstrap(db, "") is None  # повторно не создаёт


def test_first_login_requires_change_without_session(client, db):
    _bootstrap(db)
    r = _login(client)
    assert r.status_code == 200 and r.json()["must_change_password"] is True
    assert "hub_sid" not in r.cookies  # до смены пароля сессия не выдаётся
    assert client.get("/auth/me").json()["authenticated"] is False
    tok = r.json()["change_token"]
    same = client.post("/auth/password/initial", json={"change_token": tok, "current_password": TEMP,
                                                       "new_password": TEMP, "csrf": _csrf(client)})
    assert same.status_code == 400 and "временным" in same.json()["detail"]
    weak = client.post("/auth/password/initial", json={"change_token": tok, "current_password": TEMP,
                                                       "new_password": "alllowercase", "csrf": _csrf(client)})
    assert weak.status_code == 400
    ok = client.post("/auth/password/initial", json={"change_token": tok, "current_password": TEMP,
                                                     "new_password": NEW, "csrf": _csrf(client)})
    assert ok.status_code == 200
    me = client.get("/auth/me").json()
    assert me["authenticated"] and me["roles"]["admin"] and me["auth_method"] == "local"
    # токен одноразовый
    again = client.post("/auth/password/initial", json={"change_token": tok, "current_password": NEW,
                                                         "new_password": "Other-Passw0rd-9", "csrf": _csrf(client)})
    assert again.status_code == 400


def test_password_change_ends_other_sessions(client, db):
    from fastapi.testclient import TestClient

    admin(client, db)
    other = TestClient(client.app, base_url="https://hub.test")
    assert _login(other, password=NEW).status_code == 200
    assert other.get("/auth/me").json()["authenticated"]
    r = client.post("/auth/password", json={"current_password": NEW, "new_password": "Even-Newer-Passw0rd",
                                            "csrf": _csrf(client)})
    assert r.status_code == 200
    assert client.get("/auth/me").json()["authenticated"]  # текущая сессия переоформлена
    assert other.get("/auth/me").json()["authenticated"] is False  # прежние завершены


def test_lockout_after_failures(client, db):
    admin(client, db)
    c = _csrf(client)
    for _ in range(5):
        client.post("/auth/login/local", json={"username": "admin", "password": "bad", "csrf": c})
    r = client.post("/auth/login/local", json={"username": "admin", "password": NEW, "csrf": c})
    assert r.status_code == 429
    assert client.delete("/api/admin/identity/lockouts/local:admin").status_code == 200
    assert client.post("/auth/login/local", json={"username": "admin", "password": NEW, "csrf": c}).status_code == 200


def test_disable_local_auth_closes_sessions(client, db, monkeypatch, no_live_checks):
    from fastapi.testclient import TestClient

    from tests.conftest import login_as as _  # noqa: F401

    admin(client, db)
    other = TestClient(client.app, base_url="https://hub.test")
    assert _login(other, password=NEW).status_code == 200
    # выключить локальные можно только при другом способе входа; свой способ — предупреждение 409
    r = _save(client, {"local_auth_enabled": False, "oidc_enabled": True})
    assert r.status_code == 409 and any("вошли сами" in w for w in r.json()["warnings"])
    r = _save(client, {"local_auth_enabled": False, "oidc_enabled": True}, force=True)
    assert r.status_code == 200
    assert other.get("/auth/me").json()["authenticated"] is False
    from app.models import AuditLog

    assert db.query(AuditLog).filter(AuditLog.action == "identity.forced").count() == 1


def test_set_password_cli(db, capsys, monkeypatch):
    import io

    from app import manage
    from app.models import LocalUser

    monkeypatch.setattr("sys.stdin", io.StringIO(""))
    monkeypatch.setattr("sys.stdin.isatty", lambda: True, raising=False)
    assert manage.main(["set-password", "ops"]) == 0
    assert "Временный пароль" in capsys.readouterr().out
    db.expire_all()
    u = db.get(LocalUser, "ops")
    assert u.must_change and u.password_hash.startswith("pbkdf2_sha256$")


def test_unified_form_local_first_then_ad(client, db, monkeypatch):
    from app.auth import directory

    called = {}

    def fake_auth(login, password):
        called["ad"] = login
        raise directory.AuthFailed("x")

    monkeypatch.setattr(directory, "authenticate", fake_auth)
    admin(client, db)
    client.post("/auth/logout")
    assert _login(client, password=NEW, method="").status_code == 200 and "ad" not in called
    client.post("/auth/logout")
    assert _login(client, "ivanov", "whatever", method="").status_code == 401 and called["ad"] == "ivanov"


# ------------------------------------------------------------------ 8. админка: настройки
def test_settings_reason_encrypt_mask_apply(client, db, no_live_checks):
    from app.config import get_settings
    from app.models import PolicyChange, SettingValue
    from app.settings_store import MASK

    admin(client, db)
    assert _save(client, {"oidc_client_id": "x"}, reason="").status_code == 400  # причина обязательна
    r = _save(client, {"oidc_issuer": "https://kc.corp/realms/hr", "oidc_client_secret": "s3cr3t",
                       "ldap_servers": "ldaps://dc1.corp:636\nldaps://dc2.corp:636", "retention_days": "90"})
    assert r.status_code == 200, r.text
    s = get_settings()
    assert s.oidc_client_secret == "s3cr3t" and s.ldap_servers == ["ldaps://dc1.corp:636", "ldaps://dc2.corp:636"]
    assert "s3cr3t" not in db.get(SettingValue, "oidc_client_secret").value
    fields = {f["key"]: f for sec in client.get("/api/admin/settings").json()["sections"] for f in sec["fields"]}
    assert fields["oidc_client_secret"]["value"] == MASK and fields["oidc_issuer"]["source"] == "admin"
    ch = db.query(PolicyChange).order_by(PolicyChange.id.desc()).first()
    assert ch.diff["oidc_client_secret"]["new"] == MASK and ch.diff["retention_days"] == {"old": 180, "new": 90}
    _save(client, {"oidc_client_secret": MASK, "oidc_client_id": "hub2"})
    assert get_settings().oidc_client_secret == "s3cr3t" and get_settings().oidc_client_id == "hub2"


@pytest.mark.parametrize("values,needle", [
    ({"local_auth_enabled": False, "oidc_enabled": False, "ldap_enabled": False}, "ни один способ"),
    ({"ldap_servers": "ldap://dc1.corp:389", "ldap_start_tls": False}, "StartTLS"),
    ({"corp_ca_pem": "-----BEGIN PRIVATE KEY-----\nAAA\n-----END PRIVATE KEY-----"}, "закрытый ключ"),
    ({"corp_ca_pem": "мусор"}, "BEGIN CERTIFICATE"),
    ({"local_min_length": 6}, "от 8"),
    ({"login_max_failures": 2}, "от 3"),
    ({"photo_allowed_hosts": "https://photos.corp"}, "без схемы"),
    ({"database_url": "x"}, "нельзя менять"),
])
def test_hard_errors_400(client, db, values, needle):
    admin(client, db)
    r = _save(client, values, force=True)
    assert r.status_code == 400 and needle in r.json()["detail"], r.text


def test_failed_check_gives_409_and_force(client, db, monkeypatch):
    from app import checks

    def bad(st, **kw):
        st.add("Client ID и секрет принимаются", False, "неверный client id или секрет (invalid_client)")

    monkeypatch.setitem(checks.TESTS, "oidc", bad)
    admin(client, db)
    r = _save(client, {"oidc_enabled": True, "oidc_client_secret": "wrong"})
    assert r.status_code == 409 and "invalid_client" in r.json()["warnings"][0]
    assert _save(client, {"oidc_enabled": True, "oidc_client_secret": "wrong"}, force=True).status_code == 200


def test_check_uses_unsaved_values_and_saves_nothing(client, db, monkeypatch):
    from app import checks
    from app.config import get_settings

    seen = {}

    def spy(st, **kw):
        seen["issuer"] = get_settings().oidc_issuer
        st.add("x", True)

    monkeypatch.setitem(checks.TESTS, "oidc", spy)
    admin(client, db)
    r = client.post("/api/admin/settings/test/oidc", json={"values": {"oidc_issuer": "https://other/realms/x"}})
    assert r.json()["ok"] and seen["issuer"] == "https://other/realms/x"
    assert get_settings().oidc_issuer == "https://kc.test/realms/corp"


def test_four_eyes_and_rollback(client, db, no_live_checks, monkeypatch):
    from fastapi.testclient import TestClient

    from app.auth import local
    from app.config import get_settings
    from app.models import LocalUser

    monkeypatch.setenv("FOUR_EYES", "true")
    get_settings.cache_clear()
    admin(client, db)
    r = _save(client, {"login_max_failures": 10})  # ослабление → заявка
    assert r.status_code == 202
    cid = r.json()["pending"]
    assert get_settings().login_max_failures == 5
    assert client.post(f"/api/admin/settings/changes/{cid}/approve", json={}).status_code == 403  # автор не может
    db.add(LocalUser(username="second", password_hash=local.hash_password(NEW), must_change=False,
                     stamp=local.new_stamp()))
    db.commit()
    other = TestClient(client.app, base_url="https://hub.test")
    assert _login(other, "second", NEW).status_code == 200
    assert other.post(f"/api/admin/settings/changes/{cid}/approve", json={}).status_code == 200
    assert get_settings().login_max_failures == 10
    # усиление применяется сразу и откатывается
    r = _save(client, {"login_max_failures": 4})
    assert r.status_code == 200
    rid = r.json()["change_id"]
    assert client.post(f"/api/admin/settings/changes/{rid}/rollback", json={"reason": "вернуть как было"}).status_code == 200
    assert get_settings().login_max_failures == 10


def test_identity_reset(client, db, no_live_checks):
    from app import manage
    from app.config import get_settings

    admin(client, db)
    _save(client, {"oidc_client_id": "changed", "retention_days": 30})
    assert manage.main(["identity-reset"]) == 0
    assert get_settings().oidc_client_id == "pbirs-hub" and get_settings().retention_days == 30


def test_only_named_admins_warning(client, db, seed, no_live_checks):
    admin(client, db)
    r = _save(client, {"admin_ad_group_enabled": False})
    assert r.status_code == 409 and any("именных нет" in w for w in r.json()["warnings"])
    assert _save(client, {"admin_ad_group_enabled": False}, force=True).status_code == 200
    from fastapi.testclient import TestClient

    c2 = TestClient(client.app, base_url="https://hub.test")
    login_as(c2, "g-admin", "admin1")  # в группе AD администраторов, но группа выключена
    assert c2.get("/auth/me").json()["roles"]["admin"] is False


# ------------------------------------------------------------------ 8б. сертификаты УЦ
def _ca_pem(days=3650, name="Corp Root CA"):
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID

    key = ec.generate_private_key(ec.SECP256R1())
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)])
    now = dt.datetime.now(dt.UTC)
    cert = (x509.CertificateBuilder().subject_name(subject).issuer_name(subject).public_key(key.public_key())
            .serial_number(x509.random_serial_number()).not_valid_before(now - dt.timedelta(days=1))
            .not_valid_after(now + dt.timedelta(days=days))
            .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
            .sign(key, hashes.SHA256()))
    return cert.public_bytes(serialization.Encoding.PEM).decode()


def test_ca_pem_parse_and_store(client, db, no_live_checks):
    from app import tls

    admin(client, db)
    pem = _ca_pem() + _ca_pem(days=10, name="Soon CA")
    r = client.post("/api/admin/identity/ca/parse", json={"pem": pem})
    certs = r.json()["certs"]
    assert len(certs) == 2 and certs[0]["is_ca"] and certs[1]["expires_soon"]
    assert _save(client, {"corp_ca_pem": pem}).status_code == 200
    ctx = tls.context()
    assert any(c.get("subject") and ("commonName", "Soon CA") in [x[0] for x in c["subject"]]
               for c in ctx.get_ca_certs())
    assert ctx.check_hostname  # имя сервера проверяется всегда


def test_tls_error_humanized():
    import ssl

    from app.tls import humanize

    msg = humanize(ssl.SSLCertVerificationError("certificate verify failed: unable to get local issuer certificate"))
    assert "Сертификаты УЦ" in msg and "DNS-имя" in msg


# ------------------------------------------------------------------ Keycloak
def test_keycloak_client_json(client, db):
    admin(client, db)
    r = client.post("/api/admin/identity/keycloak-setup", json={"values": {}, "origin": "https://hub.corp"})
    cl = r.json()["client"]
    assert cl["redirectUris"] == ["https://hub.corp/auth/callback"]
    assert cl["directAccessGrantsEnabled"] is False and cl["attributes"]["pkce.code.challenge.method"] == "S256"
    assert "https://hub.corp/auth/signout-callback" in cl["attributes"]["post.logout.redirect.uris"]
    assert {m["protocolMapper"] for m in cl["protocolMappers"]} >= {"oidc-audience-mapper", "oidc-group-membership-mapper"}


def test_keycloak_check_detects_invalid_secret(monkeypatch):
    import httpx

    from app import checks

    meta = {"issuer": "https://kc.test/realms/corp", "authorization_endpoint": "a", "token_endpoint": "https://kc.test/t",
            "jwks_uri": "https://kc.test/j", "end_session_endpoint": "e", "code_challenge_methods_supported": ["S256"]}

    def get(url, **kw):
        if url.endswith("openid-configuration"):
            return httpx.Response(200, json=meta, request=httpx.Request("GET", url))
        return httpx.Response(200, json={"keys": [{"kid": "1", "use": "sig", "alg": "RS256"}]},
                              request=httpx.Request("GET", url))

    def post(url, **kw):
        return httpx.Response(401, json={"error": "invalid_client", "error_description": "Invalid client credentials"},
                              request=httpx.Request("POST", url))

    monkeypatch.setattr(checks.httpx, "get", get)
    monkeypatch.setattr(checks.httpx, "post", post)
    res = checks.run("oidc")
    bad = [s for s in res["steps"] if not s["ok"]]
    assert not res["ok"] and bad[0]["step"].startswith("Client ID") and "Invalid client" in bad[0]["detail"]


def test_group_source_token(client, seed, monkeypatch):
    import time

    from app.auth import sessions
    from app.config import get_settings

    monkeypatch.setenv("GROUP_SOURCE", "token")
    get_settings.cache_clear()
    sid = sessions.create({"auth_method": "oidc", "sub": "g-petrov", "username": "petrov", "mfa": True,
                           "ad_linked": True, "token_groups": ["PBIRS-Hub-Admins", "local:admins"],
                           "access_token": "x", "refresh_token": "r", "expires_at": int(time.time()) + 3600})
    client.cookies.set(get_settings().cookie_name, sid)
    me = client.get("/auth/me").json()
    assert me["roles"]["admin"] is True  # группа из токена


def test_token_groups_parsing(monkeypatch):
    from app.auth import oidc

    g = oidc.token_groups({"groups": ["/Corp/PBIRS-Analysts", "/Other/Team", "local:admins", "PBIRS-Hub-Admins"]})
    assert g == ["PBIRS-Analysts", "PBIRS-Hub-Admins"]


# ------------------------------------------------------------------ 8в. фото
JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 100
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 50


def test_photo_content_rules(monkeypatch):
    from app import photos

    assert photos.sniff(JPEG) == "image/jpeg" and photos.sniff(PNG) == "image/png"
    with pytest.raises(photos.PhotoError):
        photos.check_image(b"<svg xmlns='http://www.w3.org/2000/svg'></svg>")
    with pytest.raises(photos.PhotoError):
        photos.check_image(b"<html>")
    b64 = base64.b64encode(JPEG).decode()
    assert b64.startswith("/9j/")
    assert photos.decode_value(b64) == ("bytes", JPEG)  # base64 JPEG — не путь
    assert photos.decode_value("data:image/png;base64," + base64.b64encode(PNG).decode()) == ("bytes", PNG)
    big = b"\xff\xd8\xff" + b"\x00" * (1025 * 1024)
    with pytest.raises(photos.PhotoError):
        photos.check_image(big)


def test_photo_url_allowlist(monkeypatch):
    from app import photos

    for url in ("https://169.254.169.254/latest", "https://evil.example/p.jpg", "http://kc.test/p.jpg"):
        with pytest.raises(photos.PhotoError):
            photos.fetch_url(url)
    import httpx

    class Stream:
        def __init__(self, status, body=b"", headers=None):
            self.status_code, self._b, self.headers = status, body, headers or {}

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def iter_bytes(self):
            yield self._b

    monkeypatch.setattr(httpx, "stream", lambda *a, **k: Stream(302, headers={"location": "https://evil"}))
    with pytest.raises(photos.PhotoError, match="перенаправления"):
        photos.fetch_url("https://kc.test/p.jpg")  # сервер Keycloak разрешён по умолчанию
    monkeypatch.setattr(httpx, "stream", lambda *a, **k: Stream(200, JPEG))
    assert photos.fetch_url("https://kc.test/p.jpg") == JPEG


def test_photo_priority_and_serving(client, db, seed):
    from app import photos

    photos.store(db, "g-ivanov", JPEG, "keycloak")
    photos.store(db, "g-off", JPEG, "ad")
    assert client.get("/api/photos/g-ivanov").status_code == 401  # без входа
    login_as(client, "g-ivanov", "ivanov")
    r = client.get("/api/photos/g-ivanov")
    assert r.status_code == 200 and r.headers["content-type"] == "image/jpeg"
    assert r.headers["content-security-policy"] == "default-src 'none'"
    assert client.get("/api/photos/g-ivanov", headers={"If-None-Match": r.headers["etag"]}).status_code == 304
    assert client.get("/api/photos/g-off").status_code == 404  # отключённому — нет
    assert client.get("/auth/me").json()["photo"]["source"] == "keycloak"


# ------------------------------------------------------------------ 11. аудит
def test_audit_chain_detects_tampering(db):
    from sqlalchemy import text

    from app.audit import audit, verify_chain

    for i in range(5):
        audit(db, "tester", "test.event", str(i), n=i)
    assert verify_chain(db)["ok"]
    if db.bind.dialect.name == "postgresql":  # в Postgres изменить журнал не даёт триггер
        import pytest
        from sqlalchemy.exc import DBAPIError

        with pytest.raises(DBAPIError, match="append-only"):
            db.execute(text("UPDATE audit_log SET target = 'X' WHERE target = '2'"))
        db.rollback()
        return
    db.execute(text("UPDATE audit_log SET target = 'X' WHERE target = '2'"))  # SQLite: триггера нет
    db.commit()
    res = verify_chain(db)
    assert not res["ok"]


def test_audit_csv_formula_protection(client, db):
    from app.audit import audit

    admin(client, db)
    audit(db, "=cmd|' /C calc'!A0", "test.csv")
    body = client.get("/api/admin/audit.csv").text
    assert "'=cmd" in body


def test_prod_refuses_unsafe_start(monkeypatch):
    from app.config import get_settings
    from app.main import startup_problems

    monkeypatch.setenv("ENV", "prod")
    monkeypatch.setenv("HUB_SECRET_KEY", "short")
    get_settings.cache_clear()
    assert any("HUB_SECRET_KEY" in p for p in startup_problems())
