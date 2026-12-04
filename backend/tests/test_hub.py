import json
from datetime import datetime, timedelta, timezone

import httpx
import pytest

from tests.conftest import login_as


def now():
    return datetime.now(timezone.utc)


# ------------------------------------------------------------------ видимость
def grant(db, principal, scopes=None, toolkit=True):
    from app.models import AccessGrant

    db.add(AccessGrant(principal=principal, principal_label=principal, scope_paths=scopes or [], toolkit=toolkit))
    db.commit()


def test_no_grant_no_access(client, seed):
    login_as(client, "g-ivanov", "ivanov")
    assert client.get("/auth/me").json()["roles"]["analyst"] is False
    assert client.get("/api/reports").status_code == 403


def test_analyst_sees_only_pbirs_rights(client, db, seed):
    grant(db, "user:g-ivanov")
    login_as(client, "g-ivanov", "ivanov")
    paths = {i["path"] for i in client.get("/api/reports").json()["items"]}
    assert paths == {"/Финансы/P&L", "/Финансы/Бюджет/План", "/Продажи/Воронка"}


def test_group_grant_with_scope(client, db, seed):
    grant(db, "group:finance-analysts", ["/Финансы/Бюджет"])
    login_as(client, "g-ivanov", "ivanov")
    paths = {i["path"] for i in client.get("/api/reports").json()["items"]}
    assert paths == {"/Финансы/Бюджет/План"}


def test_broad_principals_do_not_give_visibility(client, db, seed):
    grant(db, "user:g-petrov")  # petrov только в Domain Users
    login_as(client, "g-petrov", "petrov")
    assert client.get("/api/reports").json()["items"] == []


def test_admin_sees_everything(client, seed):
    login_as(client, "g-admin", "admin1")
    paths = {i["path"] for i in client.get("/api/reports").json()["items"]}
    assert "/Секрет/Зарплаты" in paths
    assert client.get("/api/server").status_code == 200


def test_analyst_cannot_open_foreign_report_or_server(client, db, seed):
    grant(db, "user:g-ivanov")
    login_as(client, "g-ivanov", "ivanov")
    assert client.get("/api/reports/detail", params={"path": "/Секрет/Зарплаты"}).status_code == 404
    assert client.get("/api/server").status_code == 403
    assert client.get("/api/admin/grants").status_code == 403


def test_admin_requires_mfa_when_configured(client, seed, monkeypatch):
    from app.config import get_settings

    monkeypatch.setenv("ADMIN_REQUIRE_MFA", "true")
    get_settings.cache_clear()
    login_as(client, "g-admin", "admin1", method="ldap", mfa=False)
    me = client.get("/auth/me").json()
    assert me["roles"]["admin"] is False and me["admin_needs_mfa"] is True


def test_disabled_user_session_ends(client, seed):
    login_as(client, "g-off", "off")
    assert client.get("/auth/me").json()["authenticated"] is False


# ------------------------------------------------------------------ выполнения
def test_executions_dedupe_and_filter(client, db, seed):
    from app.monitoring.collectors import collect_executions

    t = now() - timedelta(minutes=10)
    rows = [
        {"ExecutionId": "e1", "ItemPath": "/Финансы/P&L", "UserName": "CORP\\ivanov", "ItemAction": "QueryData",
         "TimeStart": t, "TimeEnd": t + timedelta(seconds=2), "Status": "rsSuccess"},
        {"ExecutionId": "e2", "ItemPath": "/Секрет/Зарплаты", "UserName": "CORP\\boss", "ItemAction": "QueryData",
         "TimeStart": t, "TimeEnd": t + timedelta(seconds=1), "Status": "rsProcessingAborted"},
    ]
    assert collect_executions(db, lambda since: rows)["added"] == 2
    assert collect_executions(db, lambda since: rows)["added"] == 0
    grant(db, "user:g-ivanov")
    login_as(client, "g-ivanov", "ivanov")
    items = client.get("/api/executions").json()["items"]
    assert [i["execution_id"] for i in items] == ["e1"]
    ov = client.get("/api/overview").json()
    assert ov["views"] == 1 and ov["errors"] == 0 and ov["server"] is None


# ------------------------------------------------------------------ обновления и подписки
def test_refresh_failures_raise_alert(client, db, seed):
    from app.monitoring.collectors import collect_refreshes
    from app.pbirs.rest import PbirsClient

    pid = "11111111-1111-1111-1111-111111111111"

    def handler(req: httpx.Request):
        if req.url.path.endswith("/CacheRefreshPlans"):
            return httpx.Response(200, json={"value": [{
                "Id": pid, "CatalogItemPath": "/Финансы/P&L", "Owner": "CORP\\ivanov", "Description": "ночь",
                "ScheduleDescription": "ежедневно 03:00", "LastRunTime": "2026-11-27T01:00:00.1234567Z",
                "LastStatus": "Error: The credentials provided for the SQL source are invalid."}]})
        if "History" in req.url.path:
            return httpx.Response(200, json={"value": [{
                "SubscriptionHistoryId": 7, "StartTime": "2026-11-27T01:00:00Z", "EndTime": "2026-11-27T01:00:05Z",
                "Status": "Failed", "Message": "credentials are invalid"}]})
        return httpx.Response(404)

    c = PbirsClient(transport=httpx.MockTransport(handler))
    assert collect_refreshes(db, c) == {"plans": 1, "new_runs": 1}
    assert collect_refreshes(db, c)["new_runs"] == 0
    grant(db, "user:g-ivanov")
    login_as(client, "g-ivanov", "ivanov")
    alerts = client.get("/api/alerts").json()["items"]
    assert len(alerts) == 1 and alerts[0]["kind"] == "refresh_failed"
    assert client.get("/api/refreshes", params={"failed_only": True}).json()["plans"][0]["ok"] is False


def test_probe_alert_after_three_failures(db, seed):
    from app.models import Alert
    from app.monitoring.collectors import probe_all
    from app.pbirs.rest import PbirsClient

    c = PbirsClient(transport=httpx.MockTransport(lambda r: httpx.Response(503)))
    for _ in range(3):
        probe_all(db, c)
    kinds = {a.kind for a in db.query(Alert).all()}
    assert kinds == {"server_unavailable"}


# ------------------------------------------------------------------ агент
def test_agent_ingest(client, db, seed):
    from app.auth import tokens
    from app.models import Alert, HostMetric

    token, _ = tokens.issue(db, "agent", "a", host="PBIRS01")
    payload = {"host": "PBIRS01", "ts": now().isoformat(), "metrics": {"cpu_percent": 12.5},
               "services": [{"name": "PowerBIReportServer", "status": "Stopped"}],
               "logs": [{"ts": now().isoformat(), "message": "ERROR boom", "source": "RSPowerBI.log"}]}
    assert client.post("/api/agent/ingest", json=payload).status_code == 401
    h = {"Authorization": f"Bearer {token}"}
    assert client.post("/api/agent/ingest", json={**payload, "host": "OTHER"}, headers=h).status_code == 403
    assert client.post("/api/agent/ingest", json=payload, headers=h).status_code == 200
    assert db.query(HostMetric).count() == 1
    assert db.query(Alert).filter(Alert.kind == "service_down").count() == 1


# ------------------------------------------------------------------ вход
def test_password_login_csrf_and_lockout(client, seed, monkeypatch):
    from app.auth import directory

    def fake_auth(login, password):
        if password != "good":
            raise directory.AuthFailed("bad")
        return directory.DirUser(guid="g-ivanov", dn="CN=Ivanov", sam="ivanov", groups=["Finance-Analysts"])

    monkeypatch.setattr(directory, "authenticate", fake_auth)
    assert client.post("/auth/login/password", json={"username": "ivanov", "password": "good",
                                                     "csrf": "x"}).status_code == 403
    csrf = client.get("/auth/csrf").json()["csrf"]
    for _ in range(5):
        r = client.post("/auth/login/password", json={"username": "CORP\\ivanov", "password": "bad", "csrf": csrf})
        assert r.status_code == 401
    r = client.post("/auth/login/password", json={"username": "ivanov", "password": "good", "csrf": csrf})
    assert r.status_code == 429


def test_password_login_ok(client, seed, monkeypatch):
    from app.auth import directory

    monkeypatch.setattr(directory, "authenticate", lambda l, p: directory.DirUser(
        guid="g-ivanov", dn="CN=Ivanov", sam="ivanov", groups=["Finance-Analysts"]))
    csrf = client.get("/auth/csrf").json()["csrf"]
    r = client.post("/auth/login/password", json={"username": "ivanov", "password": "x", "csrf": csrf})
    assert r.status_code == 200
    me = client.get("/auth/me").json()
    assert me["authenticated"] and me["auth_method"] == "ldap" and me["mfa"] is False


def test_oidc_callback_links_to_ad(client, seed, monkeypatch):
    from app.auth import oidc
    from app.redis_client import set_json

    monkeypatch.setattr(oidc, "exchange_code", lambda code, v: {
        "id_token": "id", "access_token": "at", "refresh_token": "rt", "expires_at": 9999999999})
    monkeypatch.setattr(oidc, "verify_token", lambda t, audience=None, nonce=None: {
        "sub": "kc-1", "preferred_username": "IVANOV", "name": "Иван", "acr": "mfa", "nonce": nonce})
    set_json("login:st", {"verifier": "v", "nonce": "n", "next": "/reports"}, ttl=60)
    r = client.get("/auth/callback", params={"code": "c", "state": "st"}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/reports"
    me = client.get("/auth/me").json()
    assert me["sub"] == "g-ivanov" and me["mfa"] is True
    # state одноразовый
    r = client.get("/auth/callback", params={"code": "c", "state": "st"}, follow_redirects=False)
    assert "error=state" in r.headers["location"]


def test_oidc_unlinked_user_denied(client, seed, monkeypatch):
    from app.auth import oidc
    from app.redis_client import set_json

    monkeypatch.setattr(oidc, "exchange_code", lambda code, v: {"id_token": "i", "access_token": "a",
                                                                "expires_at": 9999999999})
    monkeypatch.setattr(oidc, "verify_token", lambda t, audience=None, nonce=None: {
        "sub": "kc-2", "preferred_username": "stranger"})
    set_json("login:s2", {"verifier": "v", "nonce": "n", "next": "/"}, ttl=60)
    r = client.get("/auth/callback", params={"code": "c", "state": "s2"}, follow_redirects=False)
    assert "error=not_linked" in r.headers["location"]


@pytest.mark.parametrize("value,expected", [("/a", "/a"), ("//evil", "/"), ("https://evil", "/"), ("/\\x", "/")])
def test_safe_next(value, expected):
    from app.routers.auth import safe_next

    assert safe_next(value) == expected


def test_foreign_origin_rejected(client, seed):
    login_as(client, "g-admin", "admin1")
    r = client.post("/api/admin/grants", json={"principal": "user:g-ivanov"}, headers={"Origin": "https://evil"})
    assert r.status_code == 403


# ------------------------------------------------------------------ админка
def test_admin_grant_flow_and_preview(client, seed):
    login_as(client, "g-admin", "admin1")
    found = client.get("/api/admin/directory/search", params={"q": "finance"}).json()["groups"]
    assert found[0]["principal"] == "group:finance-analysts"
    r = client.post("/api/admin/grants", json={"principal": "group:finance-analysts", "scope_paths": ["Финансы/"]})
    assert r.json()["scope_paths"] == ["/Финансы"]
    pv = client.get("/api/admin/preview", params={"user_guid": "g-ivanov"}).json()
    assert pv["visible_count"] == 3  # папка + 2 отчёта
    assert client.get("/api/admin/audit").json()["items"][0]["action"] == "grant.create"


def test_cannot_remove_self_from_local_admins(client, db, seed):
    from app.models import LocalAdmin

    db.add(LocalAdmin(user_guid="g-admin", username="admin1"))
    db.commit()
    login_as(client, "g-admin", "admin1")
    assert client.delete("/api/admin/local-admins/g-admin").status_code == 409


# ------------------------------------------------------------------ токены и LLM-шлюз
def test_personal_token_and_llm_gateway(client, db, seed, monkeypatch):
    from app.models import LlmUsage
    from app.routers import toolkit

    grant(db, "user:g-ivanov")
    login_as(client, "g-ivanov", "ivanov")
    token = client.post("/api/toolkit/tokens", json={"name": "laptop"}).json()["token"]
    client.cookies.clear()
    h = {"Authorization": f"Bearer {token}"}
    assert client.get("/auth/me", headers=h).json()["roles"]["admin"] is False

    seen = {}

    def upstream(req: httpx.Request):
        seen["body"] = json.loads(req.content)
        return httpx.Response(200, json={"choices": [{"message": {"role": "assistant", "content": "ok"}}],
                                         "usage": {"prompt_tokens": 10, "completion_tokens": 2}})

    real = httpx.AsyncClient
    monkeypatch.setattr(toolkit.httpx, "AsyncClient",
                        lambda **kw: real(transport=httpx.MockTransport(upstream), **kw))
    body = {"model": "qwen-coder", "messages": [{"role": "user", "content": "hi"}]}
    r = client.post("/llm/v1/chat/completions", json=body, headers=h)
    assert r.status_code == 200 and seen["body"]["user"] == "ivanov"
    assert client.post("/llm/v1/chat/completions", json={**body, "model": "gpt-x"}, headers=h).status_code == 403
    assert client.post("/llm/v1/chat/completions", json=body,
                       headers={"Authorization": "Bearer hubp_wrong"}).status_code == 401
    assert db.query(LlmUsage).one().prompt_tokens == 10


def test_toolkit_requires_grant_flag(client, db, seed):
    grant(db, "user:g-ivanov", toolkit=False)
    login_as(client, "g-ivanov", "ivanov")
    assert client.post("/api/toolkit/tokens", json={"name": "x"}).status_code == 403


def test_refresh_plans_fallback_when_collection_405(db, seed):
    """PBIRS отвечает 405 на GET /CacheRefreshPlans — планы собираются по каждому Power BI-отчёту."""
    from app.monitoring.collectors import collect_refreshes
    from app.pbirs.rest import PbirsClient

    rid, pid = "22222222-2222-2222-2222-222222222222", "33333333-3333-3333-3333-333333333333"
    seen = []

    def handler(req: httpx.Request):
        seen.append(req.url.path)
        if req.url.path.endswith("/v2.0/CacheRefreshPlans"):
            return httpx.Response(405, text="Method Not Allowed")
        if req.url.path.endswith("/v2.0/PowerBIReports"):
            return httpx.Response(200, json={"value": [{"Id": rid, "Path": "/Финансы/P&L"}]})
        if req.url.path.endswith(f"PowerBIReports({rid})/CacheRefreshPlans"):
            return httpx.Response(200, json={"value": [{"Id": pid, "LastStatus": "Completed",
                                                        "LastRunTime": "2026-11-27T01:00:00Z"}]})
        if "History" in req.url.path:
            return httpx.Response(200, json={"value": []})
        return httpx.Response(404)

    assert collect_refreshes(db, PbirsClient(transport=httpx.MockTransport(handler))) == {"plans": 1, "new_runs": 0}
    from app.models import RefreshPlan

    assert db.get(RefreshPlan, ("default", pid)).item_path == "/Финансы/P&L"


def test_analyst_with_empty_catalog_gets_zeros_not_500(client, db, seed):
    """Каталог ещё не загружен (SQL недоступен): аналитик видит нули, а не ошибку."""
    from sqlalchemy import select

    from app.models import CatalogItem
    from app.pbirs.visibility import filter_column

    grant(db, "user:g-petrov")
    login_as(client, "g-petrov", "petrov")
    for path in ("/api/overview", "/api/reports", "/api/refreshes", "/api/alerts"):
        r = client.get(path)
        assert r.status_code == 200, (path, r.text)
    # без символа NUL в запросе: Postgres его не принимает
    sql = str(filter_column(select(CatalogItem.path), CatalogItem.path, set()).compile(
        compile_kwargs={"literal_binds": True}))
    assert "\x00" not in sql


def test_unhandled_error_is_json_with_request_id(client, seed, monkeypatch):
    from app.routers import monitoring

    def boom(*a, **k):
        raise RuntimeError("boom")

    monkeypatch.setattr(monitoring, "visible_paths", boom)
    login_as(client, "g-admin", "admin1")
    r = client.get("/api/overview", headers={"X-Request-ID": "req-12345678"})
    assert r.status_code == 500
    assert r.json()["request_id"] == "req-12345678" and "req-12345678" in r.json()["detail"]


def test_sql_errors_are_explained():
    from app.pbirs.catalogdb import explain, server_of

    assert "1433" in explain(Exception("('HYT00', '[HYT00] Login timeout expired (0) (SQLDriverConnect)')"))
    assert server_of("DRIVER={x};SERVER=tcp:sql01.corp,1450;DATABASE=ReportServer") == ("sql01.corp", 1450, "")
    assert server_of("Server=sql01\\PBI;Database=ReportServer") == ("sql01", None, "PBI")


# ------------------------------------------------------------------ полный текст ошибок обновления
DETAILS = ("SessionID: 1dd45380-98c3-4550-8e8d-36b3f2698fdb\n"
           "[0] -1055784932: Expression.Error: ES: connection closed / timeout после 5 попыток.. В интерфейсе "
           "IDbCommand возникло исключение.\n"
           "[1] -1055784932: The command has been canceled.. В интерфейсе IDbCommand возникло исключение.\n"
           "[2] -1055129594: Текущая операция отменена, поскольку другая операция в данной транзакции "
           "завершилась неудачно.")


def _refresh_client(start: datetime, details: str | None):
    from app.pbirs.rest import PbirsClient

    pid = "22222222-2222-2222-2222-222222222222"
    iso = start.strftime("%Y-%m-%dT%H:%M:%SZ")

    def handler(req: httpx.Request):
        if req.url.path.endswith("/CacheRefreshPlans"):
            return httpx.Response(200, json={"value": [{
                "Id": pid, "CatalogItemPath": "/Финансы/P&L", "Owner": "CORP\\ivanov", "Description": "ночь",
                "ScheduleDescription": "ежедневно", "LastRunTime": iso,
                "LastStatus": "Several errors occured during data refresh. Please try again later or contact "
                              "your administrator."}]})
        if "History" in req.url.path:
            h = {"SubscriptionHistoryId": 42, "StartTime": iso,
                 "EndTime": (start + timedelta(seconds=30)).strftime("%Y-%m-%dT%H:%M:%SZ"), "Status": "Failed",
                 "Message": "Several errors occured during data refresh. Please try again later or contact your "
                            "administrator."}
            if details:
                h["Details"] = details
            return httpx.Response(200, json={"value": [h]})
        return httpx.Response(404)

    return PbirsClient(transport=httpx.MockTransport(handler)), pid


def test_refresh_error_details_shown_and_analyzed(client, db, seed):
    from app.models import LogEvent
    from app.monitoring.collectors import collect_refreshes

    start = now() - timedelta(hours=2)
    c, pid = _refresh_client(start, DETAILS)
    collect_refreshes(db, c)
    db.add_all([
        LogEvent(host="pbirs01", ts=start + timedelta(seconds=10), level="ERROR", source="RSPowerBI:session",
                 message="Refresh failed. SessionId 1dd45380-98c3-4550-8e8d-36b3f2698fdb: connection closed"),
        LogEvent(host="pbirs01", ts=start + timedelta(seconds=20), level="ERROR", source="msmdsrv",
                 message="OLE DB or ODBC error: operation canceled"),
        LogEvent(host="pbirs01", ts=start - timedelta(hours=1), level="ERROR", source="msmdsrv",
                 message="unrelated, earlier"),
    ])
    db.commit()
    login_as(client, "g-admin", "admin1")
    run = client.get("/api/refreshes").json()["runs"][0]
    assert run["details"] == DETAILS and run["session_id"] == "1dd45380-98c3-4550-8e8d-36b3f2698fdb"
    assert run["error"].startswith("Expression.Error: ES: connection closed")
    assert run["cause"]["key"] == "conn_closed"

    log = client.get("/api/refreshes/log", params={"id": run["id"]}).json()
    assert len(log["lines"]) == 3
    assert [e["source"] for e in log["items"]] == ["RSPowerBI:session", "msmdsrv"]

    d = client.get("/api/reports/detail", params={"path": "/Финансы/P&L", "days": 7}).json()
    rec = next(r for r in d["recommendations"] if r["kind"] == "refresh")
    assert "Первая ошибка: Expression.Error: ES: connection closed" in rec["detail"]
    assert rec["metrics"]["session_id"] == "1dd45380-98c3-4550-8e8d-36b3f2698fdb"
    assert any(x["key"] == "conn_closed" for x in d["diagnosis"]["causes"])

    # аналитик с доступом к отчёту видит подробности, но не чужие строки журналов без упоминания отчёта
    grant(db, "user:g-ivanov")
    login_as(client, "g-ivanov", "ivanov")
    log = client.get("/api/refreshes/log", params={"id": run["id"]}).json()
    assert log["lines"] and [e["source"] for e in log["items"]] == ["RSPowerBI:session"]
    login_as(client, "g-petrov", "petrov")
    assert client.get("/api/refreshes/log", params={"id": run["id"]}).status_code in (403, 404)


def test_refresh_details_from_catalog_when_rest_has_none(db, seed):
    from app.models import RefreshRun
    from app.monitoring import refresh_details
    from app.monitoring.collectors import collect_refreshes

    start = (now() - timedelta(hours=3)).replace(microsecond=0)
    c, pid = _refresh_client(start, None)
    collect_refreshes(db, c)
    run = db.get(RefreshRun, ("default", f"{pid}:42"))
    assert run.details == ""
    # в базе время сервера без пояса (тут UTC+3) и без совпадения id — сопоставляем по времени
    rows = [{"SubscriptionID": pid.upper(), "SubscriptionHistoryID": 999,
             "StartTime": (start + timedelta(hours=3, seconds=1)).replace(tzinfo=None), "Details": DETAILS}]
    assert refresh_details.fill_from_catalog(db, fetch=lambda ids, since: rows) == {"filled": 1}
    db.refresh(run)
    assert run.details == DETAILS


def test_agent_ingest_info_and_event_log_lines(client, db, seed):
    from app.auth import tokens
    from app.models import LogEvent
    from app.monitoring.collectors import cleanup

    token, _ = tokens.issue(db, "agent", "a", host="PBIRS01")
    long_stack = "ERROR: Refresh failed\n" + "   at Some.Frame()\n" * 1200  # ~22 000 символов
    logs_ = [{"ts": now().isoformat(), "level": "INFO", "source": "msmdsrv",
              "message": f"Processing of partition {i} started"} for i in range(1200)]
    logs_ += [{"ts": now().isoformat(), "level": "ERROR", "source": "RSPowerBI", "message": long_stack},
              {"ts": (now() - timedelta(days=40)).isoformat(), "level": "INFO", "source": "RSPowerBI",
               "message": "Refresh started, old"},
              {"ts": now().isoformat(), "level": "ERROR", "source": "EventLog:System:Service Control Manager",
               "message": "[Service Control Manager 7031] The PowerBIReportServer service terminated unexpectedly."}]
    payload = {"host": "PBIRS01", "ts": now().isoformat(), "logs": logs_}
    r = client.post("/api/agent/ingest", json=payload, headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 200 and r.json()["logs"] == len(logs_), r.text
    assert len(db.query(LogEvent).filter(LogEvent.source == "RSPowerBI", LogEvent.level == "ERROR").one().message) > 20000
    cleanup(db)
    assert db.query(LogEvent).filter(LogEvent.message == "Refresh started, old").count() == 0
    assert db.query(LogEvent).count() == len(logs_) - 1
    # на странице «Сервер» — только ошибки и предупреждения
    login_as(client, "g-admin", "admin1")
    srv = client.get("/api/server").json()["logs"]
    assert srv and all(x["level"] != "INFO" for x in srv)
