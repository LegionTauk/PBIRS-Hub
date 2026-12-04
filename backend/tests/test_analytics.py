from datetime import UTC, datetime, timedelta

import re

import httpx

from tests.conftest import login_as
from tests.test_hub import grant


def _rows():
    base = datetime.now(UTC) - timedelta(days=2)
    rows = []
    for i, ms in enumerate([1000, 2000, 3000, 4000, 30000]):
        t = base + timedelta(minutes=i)
        rows.append({"ExecutionId": f"ok{i}", "ItemPath": "/Финансы/P&L", "UserName": "CORP\\ivanov",
                     "ItemAction": "Render", "TimeStart": t, "TimeEnd": t + timedelta(milliseconds=ms),
                     "TimeDataRetrieval": int(ms * 0.8), "TimeProcessing": int(ms * 0.1),
                     "TimeRendering": int(ms * 0.1), "Status": "rsSuccess", "Format": "PBIX"})
    for i, st in enumerate(["rsErrorOpeningConnection", "rsErrorOpeningConnection",
                            "rsHttpRuntimeClientDisconnectionError"]):
        t = base + timedelta(hours=1, minutes=i)
        rows.append({"ExecutionId": f"err{i}", "ItemPath": "/Финансы/P&L", "UserName": "CORP\\petrov",
                     "ItemAction": "Render", "TimeStart": t, "TimeEnd": t + timedelta(seconds=1), "Status": st})
    t = base
    rows.append({"ExecutionId": "b1", "ItemPath": "/Финансы/Бюджет/План", "UserName": "CORP\\ivanov",
                 "ItemAction": "Render", "TimeStart": t, "TimeEnd": t + timedelta(seconds=1), "Status": "rsSuccess"})
    return rows


def test_report_list_stats_and_filters(client, db, seed):
    from app.monitoring.collectors import collect_executions

    collect_executions(db, lambda since: _rows())
    grant(db, "user:g-ivanov")
    login_as(client, "g-ivanov", "ivanov")
    data = client.get("/api/reports", params={"days": 7}).json()
    pl = next(i for i in data["items"] if i["path"] == "/Финансы/P&L")
    assert pl["views"] == 8 and pl["errors"] == 3 and pl["error_rate"] == 37.5
    assert (pl["min_ms"], pl["max_ms"], pl["avg_ms"]) == (1000, 30000, 8000)  # время только успешных
    assert pl["top_error"]["status"] == "rsErrorOpeningConnection" and pl["top_error"]["category"] == "data"
    assert data["catalog"]["items"] == 5 and data["catalog"]["source"] == "sql"
    only_err = client.get("/api/reports", params={"errors_only": True}).json()["items"]
    assert [i["path"] for i in only_err] == ["/Финансы/P&L"]
    slow = client.get("/api/reports", params={"slow_ms": 20000}).json()["items"]
    assert [i["path"] for i in slow] == ["/Финансы/P&L"]
    folder = client.get("/api/reports", params={"folder": "/Финансы/Бюджет"}).json()["items"]
    assert [i["path"] for i in folder] == ["/Финансы/Бюджет/План"]
    unused = client.get("/api/reports", params={"used": "unused"}).json()["items"]
    assert [i["path"] for i in unused] == ["/Продажи/Воронка"]
    old = (datetime.now(UTC) - timedelta(days=30)).date().isoformat()
    period = client.get("/api/reports", params={"date_from": old, "date_to": old}).json()["items"]
    assert all(i["views"] == 0 for i in period)
    assert client.get("/api/reports", params={"date_from": "2026-12-05", "date_to": "2026-12-01"}).status_code == 400


def test_report_detail_analysis(client, db, seed):
    from app.monitoring.collectors import collect_executions

    collect_executions(db, lambda since: _rows())
    login_as(client, "g-admin", "admin1")
    r = client.get("/api/reports/detail", params={"path": "/Финансы/P&L", "days": 7})
    assert r.status_code == 200, r.text
    a = r.json()["analytics"]
    assert a["duration"]["min_ms"] == 1000 and a["duration"]["max_ms"] == 30000 and a["duration"]["p50_ms"] == 3000
    assert a["error_rate"] == 37.5
    kinds = {e["status"]: e for e in a["errors"]}
    assert kinds["rsErrorOpeningConnection"]["count"] == 2 and kinds["rsErrorOpeningConnection"]["advice"]
    assert kinds["rsHttpRuntimeClientDisconnectionError"]["category"] == "client"
    text = " ".join(x["text"] for x in a["insights"])
    assert "источник" in text.lower() and "получение данных" in text
    assert r.json()["users"][0]["errors"] in (0, 3)


def test_catalog_falls_back_to_rest_when_sql_down(db, monkeypatch):
    from app.models import CatalogAcl, CatalogItem, CollectorState
    from app.monitoring import collectors
    from app.pbirs import catalogdb
    from app.pbirs.rest import PbirsClient

    def sql_down():
        raise Exception("('HYT00', '[HYT00] Login timeout expired (0) (SQLDriverConnect)')")

    monkeypatch.setattr(catalogdb, "items_with_acl", sql_down)
    fid, rid = "aaaaaaaa-0000-0000-0000-000000000001", "aaaaaaaa-0000-0000-0000-000000000002"

    def handler(req: httpx.Request):
        p = req.url.path
        if p.endswith("/v2.0/CatalogItems"):
            return httpx.Response(200, json={"value": [
                {"Id": rid, "Name": "P&L", "Path": "/Финансы/P&L", "Type": "PowerBIReport"},
                {"Id": fid, "Name": "Финансы", "Path": "/Финансы", "Type": "Folder"}]})
        if p.endswith(f"CatalogItems({fid})/Policies"):
            return httpx.Response(200, json={"InheritParentPolicy": False, "Policies": [
                {"GroupUserName": "CORP\\Finance-Analysts", "Roles": [{"Name": "Browser"}]}]})
        if p.endswith(f"CatalogItems({rid})/Policies"):
            return httpx.Response(200, json={"InheritParentPolicy": True, "Policies": []})
        return httpx.Response(404)

    res = collectors.run_collector(db, "catalog", lambda: collectors.sync_catalog_auto(
        db, lambda: PbirsClient(transport=httpx.MockTransport(handler))))
    assert res["items"] == 2 and res["source"] == "rest"
    st = db.get(CollectorState, "catalog")
    assert st.ok and "REST" in st.error and "1433" in st.error
    item = db.get(CatalogItem, ("default", rid))
    assert item.type == "PowerBIReport"
    assert db.get(CatalogAcl, ("default", rid, "corp\\finance-analysts", "Browser")) is not None  # унаследовано от папки


def _seed_logs_and_refresh(db):
    from app.models import LogEvent, RefreshPlan, RefreshRun
    from app.monitoring import logs

    logs.reset_cache()
    t = datetime.now(UTC) - timedelta(days=2) + timedelta(hours=1)
    logs.enrich(db, [
        LogEvent(host="PBI01", ts=t + timedelta(seconds=5), level="ERROR", source="ReportServerService:processing",
                 message="ERROR: Throwing Microsoft.ReportingServices.ReportProcessing.ProcessingAbortedException: "
                         "Cannot create a connection to data source 'DWH'. ---> System.Data.SqlClient.SqlException: "
                         "A network-related or instance-specific error occurred while establishing a connection"),
        LogEvent(host="PBI01", ts=t + timedelta(seconds=7), level="ERROR", source="RSPowerBI",
                 message="ERROR: Request /powerbi/%D0%A4%D0%B8%D0%BD%D0%B0%D0%BD%D1%81%D1%8B/P%26L?rs:embed=true "
                         "failed: Timeout expired. The timeout period elapsed"),
        LogEvent(host="PBI01", ts=t - timedelta(days=1), level="ERROR", source="RSPortal",
                 message="ERROR: something odd happened in module 42 for '/Секрет/Зарплаты'"),
    ])
    db.add(RefreshPlan(id="plan1", item_path="/Финансы/P&L", ok=False, last_status="Error",
                       last_run=datetime.now(UTC) - timedelta(hours=3)))
    db.add(RefreshRun(id="plan1:1", plan_id="plan1", item_path="/Финансы/P&L", ok=False, status="Failed",
                      start_time=datetime.now(UTC) - timedelta(hours=3),
                      message="Login failed for user 'CORP\\svc_dwh'. Reason: Password expired."))
    db.commit()


def test_log_lines_linked_to_reports(db, seed):
    from sqlalchemy import select

    from app.models import LogEvent

    _seed_logs_and_refresh(db)
    rows = {e.source: e for e in db.scalars(select(LogEvent))}
    assert rows["RSPowerBI"].item_path == "/Финансы/P&L" and rows["RSPowerBI"].cause == "timeout"
    assert rows["ReportServerService:processing"].item_path == "" and rows["ReportServerService:processing"].cause == "network"
    assert rows["RSPortal"].item_path == "/Секрет/Зарплаты" and rows["RSPortal"].cause == ""
    from app.monitoring import logs

    n = logs.enrich(db, [LogEvent(host=e.host, ts=e.ts, level=e.level, source=e.source, message=e.message)
                         for e in rows.values()])
    assert n == 0  # повторная отправка агентом не дублирует записи


def test_path_matcher():
    from app.monitoring.logs import PathMatcher

    m = PathMatcher(["/Финансы/P&L", "/Финансы/P&L 2", "/Продажи/Воронка"])
    assert m.find("for item '/Финансы/P&L 2' failed") == "/Финансы/P&L 2"
    assert m.find("path=/финансы/p&l, user") == "/Финансы/P&L"
    assert m.find("/Финансы/P&Lx") == ""
    assert m.find("nothing here /tmp/x") == ""


def test_diagnose_rules():
    from app.monitoring.diagnose import diagnose_text, short, summarize

    assert diagnose_text("Login failed for user 'x'")["key"] == "db_login"
    assert diagnose_text("Timeout expired. The timeout period elapsed")["key"] == "timeout"
    assert diagnose_text("Expression.Error: The column 'Amount' of the table wasn't found.")["key"] == "schema_column"
    assert diagnose_text("всё хорошо") is None
    assert "at Foo" not in short("Boom happened   at Foo.Bar(x)\n at Baz()")
    assert summarize(["Login failed for user a", "login failed for user b", "deadlock victim"])[0]["count"] == 2


def test_detail_diagnosis_from_logs_and_refresh(client, db, seed):
    from app.monitoring.collectors import collect_executions

    collect_executions(db, lambda since: _rows())
    _seed_logs_and_refresh(db)
    login_as(client, "g-admin", "admin1")
    d = client.get("/api/reports/detail", params={"path": "/Финансы/P&L", "days": 7}).json()
    keys = {c["key"] for c in d["diagnosis"]["causes"]}
    assert {"network", "db_login", "timeout"} <= keys  # network — непривязанная ошибка рядом по времени
    assert any(r["kind"] == "refresh" for r in d["recommendations"])
    assert d["diagnosis"]["conclusion"][0]["text"].startswith("Основная причина")
    lg = client.get("/api/reports/logs", params={"path": "/Финансы/P&L", "days": 7}).json()
    assert lg["total"] == 2 and lg["analysis"]["linked"] == 1
    assert client.get("/api/reports/logs", params={"path": "/Финансы/P&L", "days": 7, "cause": "timeout"}).json()["total"] == 1
    # аналитик видит записи, где отчёт назван явно, но не чужие ошибки сервера рядом по времени
    grant(db, "user:g-ivanov")
    login_as(client, "g-ivanov", "ivanov")
    lg = client.get("/api/reports/logs", params={"path": "/Финансы/P&L", "days": 7}).json()
    assert [i["source"] for i in lg["items"]] == ["RSPowerBI"]
    assert client.get("/api/reports/logs", params={"path": "/Секрет/Зарплаты"}).status_code == 404


def test_insights_recommendations(client, db, seed):
    from app.monitoring.collectors import collect_executions

    collect_executions(db, lambda since: _rows())
    _seed_logs_and_refresh(db)
    login_as(client, "g-admin", "admin1")
    data = client.get("/api/insights", params={"days": 30}).json()
    kinds = {(r["kind"], r["path"]) for r in data["recommendations"]}
    assert ("errors", "/Финансы/P&L") in kinds and ("refresh", "/Финансы/P&L") in kinds
    assert ("unused", "/Продажи/Воронка") in kinds
    refresh = next(r for r in data["recommendations"] if r["kind"] == "refresh")
    assert "пароль" in refresh["action"].lower()
    assert data["recommendations"][0]["priority"] == "high"
    assert data["summary"]["views"] == 9 and len(data["hours"]) >= 1


def test_executions_filters_and_excel(client, db, seed):
    import io

    from openpyxl import load_workbook

    from app.monitoring.collectors import collect_executions

    collect_executions(db, lambda since: _rows())
    grant(db, "user:g-ivanov")
    login_as(client, "g-ivanov", "ivanov")
    r = client.get("/api/executions", params={"days": 7, "category": "data"}).json()
    assert r["total"] == 2 and all(i["error"]["category"] == "data" for i in r["items"])
    assert client.get("/api/executions", params={"days": 7, "user": "petrov"}).json()["total"] == 3
    assert client.get("/api/executions", params={"days": 7, "folder": "/Финансы/Бюджет"}).json()["total"] == 1
    x = client.get("/api/export/executions.xlsx", params={"days": 7, "errors_only": True})
    assert x.status_code == 200 and x.headers["content-type"].startswith("application/vnd.openxml")
    wb = load_workbook(io.BytesIO(x.content))
    assert wb.sheetnames == ["Посещения", "По отчётам", "Ошибки по типам"]
    ws = wb["Посещения"]
    assert ws.max_row == 4 and ws["N2"].value == "Да" and ws["Q2"].value
    rep = load_workbook(io.BytesIO(client.get("/api/export/reports.xlsx", params={"days": 7}).content))["Отчёты"]
    assert rep["A1"].value == "Отчёт" and rep.max_row >= 3
    ins = client.get("/api/export/insights.xlsx", params={"days": 30})
    assert load_workbook(io.BytesIO(ins.content))["Рекомендации"]["A2"].value in ("Высокий", "Средний", "Низкий",
                                                                                 "Для сведения")


def test_excel_formula_injection_is_neutralised():
    import io

    from openpyxl import load_workbook

    from app import xlsx

    wb = load_workbook(io.BytesIO(xlsx.build([("s", ["a"], [["=HYPERLINK(\"x\")"]])])))
    assert wb["s"]["A2"].value.startswith("'=")


def test_explain_uses_llm(client, db, seed, monkeypatch):
    from app import llm
    from app.monitoring.collectors import collect_executions

    collect_executions(db, lambda since: _rows())
    login_as(client, "g-admin", "admin1")
    r = client.post("/api/reports/explain", json={"path": "/Финансы/P&L"})
    assert r.status_code == 200 and r.json()["source"] == "rules", r.text  # без LLM — вывод по правилам
    assert "Что сделать" in r.json()["text"] and "внутренняя LLM не настроена" in r.json()["reasons"]
    from app.config import base_settings

    monkeypatch.setenv("LLM_DEFAULT_MODEL", "qwen")
    base_settings.cache_clear()
    sent = {}

    def fake_post(url, **kw):
        sent.update(kw["json"])
        return httpx.Response(200, json={"choices": [{"message": {"content": "Вывод: источник недоступен."}}]},
                              request=httpx.Request("POST", url))

    monkeypatch.setattr(llm.httpx, "post", fake_post)
    r = client.post("/api/reports/explain", json={"path": "/Финансы/P&L", "days": 7})
    assert r.status_code == 200, r.text
    assert r.json()["source"] == "internal" and r.json()["text"].startswith("Вывод")
    assert "rsErrorOpeningConnection" in sent["messages"][0]["content"]
    login_as(client, "g-petrov", "petrov")
    assert client.post("/api/reports/explain", json={"path": "/Финансы/P&L"}).status_code in (403, 404)


def test_explain_falls_back_to_external_llm_with_masking(client, db, seed, monkeypatch):
    from app import llm
    from app.config import base_settings
    from app.monitoring.collectors import collect_executions

    collect_executions(db, lambda since: _rows())
    monkeypatch.setenv("LLM_ENABLED", "true")
    monkeypatch.setenv("LLM_DEFAULT_MODEL", "qwen")
    monkeypatch.setenv("LLM_FALLBACK_ENABLED", "true")
    monkeypatch.setenv("LLM_FALLBACK_API_KEY", "sk-test")
    base_settings.cache_clear()

    def down(url, **kw):
        raise httpx.ConnectError("refused")

    seen = {}

    def fake_anthropic(p, prompt, timeout):
        seen.update(prompt=prompt, model=p.model)
        label = next(t for t in ("<user1>", "<user2>") if t in prompt)
        return f"Проблема у пользователя {label}."

    monkeypatch.setattr(llm.httpx, "post", down)
    monkeypatch.setattr(llm, "_call_anthropic", fake_anthropic)
    login_as(client, "g-admin", "admin1")
    r = client.post("/api/reports/explain", json={"path": "/Финансы/P&L", "days": 7})
    j = r.json()
    assert r.status_code == 200 and j["source"] == "fallback" and j["masked"], r.text
    assert seen["model"] == "claude-opus-5-5"
    assert "CORP\\" not in seen["prompt"] and "ivanov" not in seen["prompt"].lower()
    assert "<user" not in j["text"] and "внутренняя LLM (qwen) не ответила" in j["reasons"][0]


def test_masker_roundtrip():
    from app.llm import Masker

    m = Masker(names=["CORP\\ivanov"])
    t = m.mask("CORP\\ivanov открыл https://pbirs.corp.local/reports, сервер sql01.corp.local 10.1.2.3, a@b.ru")
    assert "ivanov" not in t and "corp.local" not in t and "10.1.2.3" not in t and "a@b.ru" not in t
    assert m.unmask(t).startswith("CORP\\ivanov открыл https://pbirs.corp.local/reports")
    assert "C:\\Program Files\\Microsoft" in Masker().mask("C:\\Program Files\\Microsoft")


def test_sql_setup_script(client, seed, monkeypatch):
    from app.config import base_settings

    monkeypatch.setenv("PBIRS_SQL_DSN", "DRIVER={ODBC Driver 18 for SQL Server};SERVER=sql01,50123;"
                                        "DATABASE=ReportServer$PBI;UID=hub_reader;PWD=x")
    base_settings.cache_clear()
    login_as(client, "g-admin", "admin1")
    j = client.get("/api/admin/sql-setup").json()
    assert j["login"] == "hub_reader" and j["port"] == 50123 and "PWD=x" not in str(j)
    assert "[hub_reader]" in j["script"] and "USE [ReportServer$PBI]" in j["script"]
    assert "GRANT SELECT ON dbo.ExecutionLog3" in j["script"]


def test_excel_dates_in_user_timezone():
    import io
    from datetime import datetime as dt

    from openpyxl import load_workbook

    from app import xlsx

    t = dt(2026, 12, 1, 9, 0, tzinfo=UTC)
    ws = load_workbook(io.BytesIO(xlsx.build([("s", ["Начало (UTC)"], [[t]])], "Europe/Moscow")))["s"]
    assert ws["A1"].value == "Начало (Europe/Moscow)" and ws["A2"].value.hour == 12
    ws = load_workbook(io.BytesIO(xlsx.build([("s", ["Начало (UTC)"], [[t]])], "Bad/Zone")))["s"]
    assert ws["A1"].value == "Начало (UTC)" and ws["A2"].value.hour == 9


def test_storage_usage_and_purge(client, db, seed):
    from app.monitoring.collectors import collect_executions

    collect_executions(db, lambda since: _rows())
    _seed_logs_and_refresh(db)
    login_as(client, "g-admin", "admin1")
    u = client.get("/api/admin/storage").json()
    by = {i["key"]: i for i in u["items"]}
    assert by["logs"]["rows"] == 3 and by["executions"]["rows"] == 9 and u["disk"]["total"] > 0
    assert u["database"]["dialect"] in ("sqlite", "postgresql")
    # без причины — нельзя
    assert client.post("/api/admin/storage/purge", json={"kinds": ["logs"], "older_than_days": 1}).status_code == 422
    r = client.post("/api/admin/storage/purge", json={"kinds": ["logs"], "older_than_days": 2, "vacuum": "analyze",
                                                       "reason": "освободить место"})
    assert r.status_code == 200, r.text
    assert r.json()["deleted"]["logs"] == 1  # запись трёхдневной давности
    r = client.post("/api/admin/storage/purge", json={"kinds": ["logs", "executions"], "older_than_days": 0,
                                                       "vacuum": "full", "reason": "освободить место"})
    assert r.json()["deleted"] == {"logs": 2, "executions": 9}
    assert client.post("/api/admin/storage/purge", json={"kinds": ["audit"], "older_than_days": 0,
                                                          "reason": "попытка"}).status_code == 400
    audit = client.get("/api/admin/audit").json()
    assert any(a["action"] == "storage.purge" for a in audit.get("items", audit))
    grant(db, "user:g-ivanov")
    login_as(client, "g-ivanov", "ivanov")
    assert client.get("/api/admin/storage").status_code == 403


def test_english_responses(client, db, seed):
    from app.monitoring.collectors import collect_executions

    collect_executions(db, lambda since: _rows())
    login_as(client, "g-admin", "admin1")
    client.cookies.set("hub_lang", "en")
    try:
        d = client.get("/api/reports/detail", params={"path": "/Финансы/P&L", "days": 7}).json()
        assert d["item"]["path"] == "/Финансы/P&L"  # пути не переводятся
        recs = d["recommendations"]
        assert recs and not any(re.search("[А-Яа-я]", r["title"] + r["action"]) for r in recs), recs
        errs = d["analytics"]["errors"]
        assert errs and errs[0]["category_label"] in ("Data source", "Other", "Access", "Timeout", "Parameters",
                                                       "Rendering", "Report server", "User cancelled")
        r = client.post("/api/reports/explain", json={"path": "/Финансы/P&L"}).json()
        assert r["source"] == "rules" and "What to do, by priority:" in r["text"], r["text"]
        assert "internal LLM is not configured" in r["reasons"]
        r = client.get("/api/reports/detail", params={"path": "/Финансы/P&L", "date_from": "2026-02-01",
                                                      "date_to": "2026-01-01"})
        assert r.status_code == 400 and r.json()["detail"] == "The period start must be before its end"
        s = client.get("/api/admin/settings").json()
        labels = [f["label"] for sec in s["sections"] for f in sec["fields"]]
        cyr = [x for x in labels if re.search("[А-Яа-я]", x)]
        assert not cyr, cyr
    finally:
        client.cookies.delete("hub_lang")
    assert re.search("[А-Яа-я]", client.get("/api/reports/detail", params={"path": "/Финансы/P&L"}).json()
                     ["recommendations"][0]["title"])


def test_demo_seed(client, db):
    from app import demo

    demo.ensure_demo_user(db)
    st = demo.seed(db)
    assert st["executions"] > 500 and st["logs"] > 10
    assert "skipped" in demo.seed(db)
    login_as_local = client.post("/auth/login/local", json={"username": demo.DEMO_LOGIN, "password": demo.DEMO_PASSWORD,
                                                            "csrf": client.get("/auth/csrf").json()["csrf"]})
    assert login_as_local.status_code == 200, login_as_local.text
    items = client.get("/api/reports", params={"days": 30}).json()["items"]
    kinds = {i["kind"] for r in items for i in r.get("issues", [])}
    assert {"errors", "slow", "refresh", "unused"} <= kinds, kinds
