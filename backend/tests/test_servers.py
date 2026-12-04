"""Несколько серверов PBIRS в одном хабе: данные и права по паре (сервер, путь), сводка, управление серверами."""
from datetime import UTC, datetime, timedelta

import httpx

from tests.conftest import login_as
from tests.test_hub import grant


def _branch(db, enabled=True):
    """Второй сервер «branch»: тот же путь /Финансы/P&L, но у Finance-Analysts там прав нет."""
    from app.models import PbirsServer
    from app.monitoring.collectors import sync_catalog
    from app.settings_store import _encrypt

    db.add(PbirsServer(id="branch", name="Филиал", url="https://pbirs-branch.corp.local", auth="ntlm",
                       username="CORP\\svc", secrets=_encrypt({"password": "p@ss", "sql_dsn": "DRIVER=x;PWD=1"}),
                       enabled=enabled))
    db.commit()
    rows = [
        {"ItemID": "00000000-0000-0000-0000-000000000002", "Path": "/Финансы/P&L", "Name": "P&L", "Type": 13,
         "ModifiedDate": None, "UserName": "CORP\\Branch-Analysts", "RoleName": "Browser"},
        {"ItemID": "00000000-0000-0000-0000-0000000000b1", "Path": "/Склад/Остатки", "Name": "Остатки", "Type": 2,
         "ModifiedDate": None, "UserName": "CORP\\ivanov", "RoleName": "Browser"},
    ]
    return sync_catalog(db, rows, server="branch")


def _execs(path, n, prefix, status="rsSuccess"):
    base = datetime.now(UTC) - timedelta(hours=2)
    return [{"ExecutionId": f"{prefix}{i}", "ItemPath": path, "UserName": "CORP\\ivanov", "ItemAction": "Render",
             "TimeStart": base + timedelta(minutes=i), "TimeEnd": base + timedelta(minutes=i, seconds=2),
             "Status": status} for i in range(n)]


def test_same_guid_and_path_on_two_servers_do_not_collide(db, seed):
    from sqlalchemy import func, select

    from app.models import CatalogItem

    stats = _branch(db)
    assert stats["items"] == 2 and stats["server"] == "branch"
    # каталог основного сервера не стёрт синком филиала
    assert db.scalar(select(func.count()).select_from(CatalogItem).where(CatalogItem.server == "default")) == 5
    assert db.get(CatalogItem, ("branch", "00000000-0000-0000-0000-000000000002")).path == "/Финансы/P&L"


def test_executions_have_separate_cursors_per_server(db, seed):
    from sqlalchemy import func, select

    from app.models import CollectorState, Execution
    from app.monitoring.collectors import collect_executions
    from app.pbirs import servers

    _branch(db)
    branch = servers.get(db, "branch")
    # одинаковые ExecutionId на двух серверах — это разные просмотры
    assert collect_executions(db, lambda since: _execs("/Финансы/P&L", 3, "x"))["added"] == 3
    rows = _execs("/Финансы/P&L", 2, "x")
    fetch = lambda since: [r for r in rows if r["TimeStart"] > since]  # noqa: E731  как WHERE TimeStart > ?
    assert collect_executions(db, fetch, server=branch)["added"] == 2
    assert collect_executions(db, fetch, server=branch)["added"] == 0
    by = dict(db.execute(select(Execution.server, func.count()).group_by(Execution.server)).all())
    assert by == {"default": 3, "branch": 2}
    assert db.get(CollectorState, "executions@branch").cursor and db.get(CollectorState, "executions").cursor


def test_visibility_is_per_server(client, db, seed):
    from app.monitoring.collectors import collect_executions
    from app.pbirs import servers

    _branch(db)
    collect_executions(db, lambda since: _execs("/Финансы/P&L", 3, "d"))
    collect_executions(db, lambda since: _execs("/Финансы/P&L", 4, "b"), server=servers.get(db, "branch"))
    grant(db, "user:g-ivanov")
    login_as(client, "g-ivanov", "ivanov")
    items = client.get("/api/reports").json()["items"]
    keys = {(i["server"], i["path"]) for i in items}
    # P&L филиала не видна (нет прав в PBIRS филиала), личные права ivanov на филиале — видны
    assert ("default", "/Финансы/P&L") in keys and ("branch", "/Склад/Остатки") in keys
    assert ("branch", "/Финансы/P&L") not in keys
    pl = next(i for i in items if i["path"] == "/Финансы/P&L")
    assert pl["views"] == 3  # просмотры филиала не смешались
    assert client.get("/api/reports/detail", params={"path": "/Финансы/P&L", "server": "branch"}).status_code == 404
    assert client.get("/api/reports/detail", params={"path": "/Финансы/P&L"}).json()["analytics"]["views"] == 3
    only_branch = client.get("/api/reports", params={"server": "branch"}).json()["items"]
    assert {i["path"] for i in only_branch} == {"/Склад/Остатки"}
    ex = client.get("/api/executions", params={"report": "/Финансы/P&L", "server": "branch"}).json()
    assert ex["total"] == 0


def test_admin_sees_both_servers_and_servers_overview(client, db, seed):
    from app.models import Probe
    from app.monitoring.collectors import collect_executions
    from app.pbirs import servers

    _branch(db)
    collect_executions(db, lambda since: _execs("/Финансы/P&L", 3, "d"))
    collect_executions(db, lambda since: _execs("/Финансы/P&L", 4, "b", status="rsErrorOpeningConnection"),
                       server=servers.get(db, "branch"))
    db.add(Probe(server="branch", target="api", ok=False, latency_ms=0, error="HTTP 503"))
    db.commit()
    login_as(client, "g-admin", "admin1")
    keys = {(i["server"], i["path"]) for i in client.get("/api/reports").json()["items"]}
    assert {("default", "/Финансы/P&L"), ("branch", "/Финансы/P&L")} <= keys
    d = client.get("/api/reports/detail", params={"path": "/Финансы/P&L", "server": "branch"}).json()
    assert d["item"]["server_name"] == "Филиал" and d["analytics"]["views"] == 4
    ov = client.get("/api/servers").json()
    by = {s["id"]: s for s in ov["items"]}
    assert ov["multi"] and set(by) == {"default", "branch"}
    assert by["branch"]["views"] == 4 and by["branch"]["errors"] == 4 and by["branch"]["status"] == "bad"
    assert by["default"]["views"] == 3 and by["branch"]["url"].startswith("https://pbirs-branch")
    assert client.get("/api/overview", params={"server": "branch"}).json()["views"] == 4
    assert client.get("/api/overview").json()["views"] == 7


def test_analyst_servers_overview_has_no_infrastructure(client, db, seed):
    _branch(db)
    grant(db, "user:g-ivanov")
    login_as(client, "g-ivanov", "ivanov")
    items = client.get("/api/servers").json()["items"]
    assert {s["id"] for s in items} == {"default", "branch"}
    assert all("url" not in s and "probes" not in s for s in items)


def test_server_crud_keeps_secrets(client, db, seed):
    from sqlalchemy import select

    from app.models import AuditLog, PbirsServer
    from app.pbirs import servers

    login_as(client, "g-admin", "admin1")
    body = {"id": "Spb-01", "name": "СПб", "url": "https://pbirs-spb.corp.local/reports/", "auth": "ntlm",
            "username": "CORP\\svc", "password": "secret-1", "sql_dsn": "DRIVER=x;SERVER=s;PWD=2"}
    r = client.post("/api/admin/servers", json=body)
    assert r.status_code == 200, r.text
    assert r.json()["url"] == "https://pbirs-spb.corp.local" and r.json()["has_password"]
    assert "secret-1" not in r.text
    row = db.get(PbirsServer, "spb-01")
    assert row is not None and "secret-1" not in row.secrets  # зашифровано
    assert client.post("/api/admin/servers", json={**body, "id": "spb-01"}).status_code == 409
    assert client.post("/api/admin/servers", json={**body, "id": "default"}).status_code == 400
    assert client.post("/api/admin/servers", json={**body, "id": "bad id"}).status_code == 400
    # правка без пароля (маска) пароль не теряет
    r = client.put("/api/admin/servers/spb-01", json={**body, "name": "Санкт-Петербург", "password": "••••••••",
                                                       "sql_dsn": None, "enabled": False})
    assert r.status_code == 200
    db.expire_all()
    cfg = servers.get(db, "spb-01")
    assert (cfg.name, cfg.password, cfg.sql_dsn, cfg.enabled) == ("Санкт-Петербург", "secret-1",
                                                                  "DRIVER=x;SERVER=s;PWD=2", False)
    listed = client.get("/api/admin/servers").json()["items"]
    assert [s["id"] for s in listed] == ["default", "spb-01"] and "secret-1" not in str(listed)
    assert client.put("/api/admin/servers/default", json=body).status_code == 400
    assert client.post("/api/admin/servers/default/delete", json={}).status_code == 400
    actions = set(db.scalars(select(AuditLog.action)))
    assert {"server.create", "server.update"} <= actions


def test_delete_server_with_purge(client, db, seed):
    from sqlalchemy import func, select

    from app.models import CatalogItem, Execution
    from app.monitoring.collectors import collect_executions
    from app.pbirs import servers

    _branch(db)
    collect_executions(db, lambda since: _execs("/Склад/Остатки", 2, "b"), server=servers.get(db, "branch"))
    login_as(client, "g-admin", "admin1")
    r = client.post("/api/admin/servers/branch/delete", json={"purge": True, "reason": "закрыли филиал"})
    assert r.status_code == 200 and r.json()["deleted"] >= 4
    assert servers.get(db, "branch") is None
    assert db.scalar(select(func.count()).select_from(Execution).where(Execution.server == "branch")) == 0
    assert db.scalar(select(func.count()).select_from(CatalogItem).where(CatalogItem.server == "default")) == 5


def test_agent_token_bound_to_server(client, db, seed):
    from sqlalchemy import select

    from app.models import HostMetric, LogEvent

    _branch(db)
    login_as(client, "g-admin", "admin1")
    assert client.post("/api/admin/agents", json={"host": "X", "server": "nope"}).status_code == 400
    tok = client.post("/api/admin/agents", json={"host": "PBIRS-BR01", "server": "branch"}).json()
    assert tok["server"] == "branch"
    r = client.post("/api/agent/ingest", headers={"Authorization": f"Bearer {tok['token']}"},
                    json={"host": "PBIRS-BR01", "ts": datetime.now(UTC).isoformat(), "metrics": {"cpu_percent": 12},
                          "logs": [{"ts": datetime.now(UTC).isoformat(), "level": "ERROR", "source": "RS",
                                    "message": "Report: /Склад/Остатки failed"}]})
    assert r.status_code == 200, r.text
    assert db.scalar(select(HostMetric.server).where(HostMetric.host == "PBIRS-BR01")) == "branch"
    ev = db.scalar(select(LogEvent).where(LogEvent.host == "PBIRS-BR01"))
    assert ev.server == "branch" and ev.item_path == "/Склад/Остатки"  # путь найден в каталоге филиала
    srv = {s["id"]: s for s in client.get("/api/servers").json()["items"]}
    assert srv["branch"]["agents"][0]["host"] == "PBIRS-BR01" and srv["default"]["agents"] == []


def test_probe_and_refresh_alerts_are_per_server(db, seed):
    from sqlalchemy import select

    from app.models import Alert, RefreshPlan
    from app.monitoring.collectors import collect_refreshes, probe_all
    from app.pbirs import servers
    from app.pbirs.rest import PbirsClient

    _branch(db)
    branch = servers.get(db, "branch")
    pid = "11111111-1111-1111-1111-111111111111"

    def handler(req: httpx.Request):
        if req.url.path.endswith("/CacheRefreshPlans"):
            return httpx.Response(200, json={"value": [{"Id": pid, "CatalogItemPath": "/Финансы/P&L",
                                                        "LastStatus": "Error: login failed"}]})
        if "History" in req.url.path:
            return httpx.Response(200, json={"value": []})
        return httpx.Response(503)

    for cfg in (None, branch):
        collect_refreshes(db, PbirsClient(transport=httpx.MockTransport(handler), server=cfg))
    assert db.get(RefreshPlan, ("default", pid)) and db.get(RefreshPlan, ("branch", pid))
    for _ in range(3):
        probe_all(db, PbirsClient(transport=httpx.MockTransport(handler), server=branch))
    alerts = {(a.server, a.key) for a in db.scalars(select(Alert).where(Alert.resolved.is_(False)))}
    assert ("default", f"refresh:{pid}") in alerts and ("branch", f"branch:refresh:{pid}") in alerts
    assert ("branch", "branch:probe:api") in alerts
    msg = db.scalar(select(Alert.message).where(Alert.key == "branch:probe:api"))
    assert msg.startswith("Филиал недоступен")


def test_filter_column_by_server():
    from sqlalchemy import select
    from sqlalchemy.dialects import sqlite

    from app.models import Execution
    from app.pbirs.visibility import Visible, filter_column, restrict

    sql = str(filter_column(select(Execution.id), Execution.item_path,
                            Visible({"default": {"/a"}, "branch": None})).compile(dialect=sqlite.dialect()))
    assert "executions.server" in sql and "executions.item_path IN" in sql
    assert "false" in str(filter_column(select(Execution.id), Execution.item_path, Visible()).compile(
        dialect=sqlite.dialect())).lower() or "0 = 1" in str(filter_column(
            select(Execution.id), Execution.item_path, Visible()).compile(dialect=sqlite.dialect()))
    v = Visible({"default": {"/a"}, "branch": {"/b"}})
    assert restrict(v, "branch").by_server == {"branch": {"/b"}}
    assert restrict(None, "branch").by_server == {"branch": None}
    assert restrict(v, "") is v
    assert v.allows("branch", "/b") and not v.allows("default", "/b")
    assert sorted(v) == ["/a", "branch:/b"] and len(v) == 2


def test_refresh_details_and_log_are_per_server(client, db, seed):
    """Один и тот же план обновления на двух серверах: подробности ошибки и журнал обновления не смешиваются."""
    from app.models import LogEvent
    from app.monitoring.collectors import collect_refreshes
    from app.pbirs import servers
    from app.pbirs.rest import PbirsClient
    from tests.test_hub import DETAILS, _refresh_client

    _branch(db)
    start = datetime.now(UTC) - timedelta(hours=2)
    c, pid = _refresh_client(start, DETAILS)
    collect_refreshes(db, c)
    collect_refreshes(db, PbirsClient(transport=c.http._transport, server=servers.get(db, "branch")))
    sid = "1dd45380-98c3-4550-8e8d-36b3f2698fdb"
    db.add_all([LogEvent(server="default", host="pbirs01", ts=start + timedelta(seconds=10), level="ERROR",
                         source="RSPowerBI", message=f"main SessionId {sid}"),
                LogEvent(server="branch", host="branch01", ts=start + timedelta(seconds=10), level="ERROR",
                         source="RSPowerBI", message=f"branch SessionId {sid}")])
    db.commit()
    login_as(client, "g-admin", "admin1")
    runs = client.get("/api/refreshes").json()["runs"]
    assert {r["server"] for r in runs} == {"default", "branch"} and all(r["details"] == DETAILS for r in runs)
    for srv_id, host in (("default", "pbirs01"), ("branch", "branch01")):
        log = client.get("/api/refreshes/log", params={"id": f"{pid}:42", "server": srv_id}).json()
        assert log["run"]["server"] == srv_id
        assert [e["host"] for e in log["items"]] == [host]
