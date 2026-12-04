"""Чтение базы каталога ReportServer (SQL Server 2019). Только SELECT, учётка только на чтение."""
from __future__ import annotations

import re
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime

from ..config import get_settings

# Тип элемента dbo.Catalog.Type
ITEM_TYPES = {
    1: "Folder", 2: "Report", 3: "Resource", 4: "LinkedReport", 5: "DataSource", 6: "Model",
    7: "ReportPart", 8: "Dataset", 11: "Kpi", 12: "MobileReport", 13: "PowerBIReport", 14: "ExcelWorkbook",
}

SQL_ITEMS_ACL = """
SELECT CAST(c.ItemID AS varchar(36)) AS ItemID, c.Path, c.Name, c.Type, c.ModifiedDate,
       u.UserName, r.RoleName
FROM dbo.Catalog AS c
JOIN dbo.PolicyUserRole AS pur ON pur.PolicyID = c.PolicyID
JOIN dbo.Users AS u ON u.UserID = pur.UserID
JOIN dbo.Roles AS r ON r.RoleID = pur.RoleID
WHERE c.Type IN (1, 2, 4, 5, 8, 11, 12, 13, 14) AND c.Path <> ''
"""

SQL_EXECUTIONS = """
SELECT TOP (?) CAST(ExecutionId AS varchar(64)) AS ExecutionId, ItemPath, UserName, ItemAction,
       TimeStart, TimeEnd, TimeDataRetrieval, TimeProcessing, TimeRendering,
       Source, Status, Format, ByteCount, [RowCount]
FROM dbo.ExecutionLog3
WHERE TimeStart > ?
ORDER BY TimeStart
"""


def server_of(dsn: str) -> tuple[str, int | None, str]:
    """SERVER= из строки подключения: (хост, порт или None, именованный экземпляр)."""
    m = re.search(r"(?i)(?:^|;)\s*(?:server|address|addr)\s*=\s*([^;]+)", dsn)
    raw = (m.group(1).strip() if m else "").removeprefix("tcp:")
    host, _, port = raw.partition(",")
    host, _, instance = host.partition("\\")
    return host.strip(), int(port) if port.strip().isdigit() else None, instance.strip()


def explain(e: Exception) -> str:
    """Понятное объяснение типовых ошибок ODBC."""
    t = str(e)
    if "HYT00" in t or "Login timeout" in t:
        return ("SQL Server не ответил на подключение за 10 с: проверьте имя сервера и порт в строке подключения, "
                "DNS из контейнера, доступ с сервера хаба до SQL по TCP (обычно 1433) через межсетевой экран; "
                "для именованного экземпляра укажите порт явно (SERVER=host,порт), UDP 1434 обычно закрыт")
    if "28000" in t or "Login failed" in t:
        return "SQL Server отклонил логин: проверьте UID/PWD и что вход по SQL-логину разрешён на сервере (смешанный режим проверки подлинности)"
    if "permission was denied" in t or "(229)" in t:
        return ("У логина нет права SELECT на объект базы ReportServer: выполните скрипт из «Настройки → PBIRS → "
                "Что настроить на SQL Server»")
    if "Cannot open database" in t or "(4060)" in t:
        return ("Логин не может открыть базу: проверьте DATABASE= (имя базы каталога PBIRS) и что для логина создан "
                "пользователь в этой базе")
    if "certificate" in t.lower() or "SSL" in t:
        return ("Не доверяем сертификату SQL Server: добавьте корпоративный УЦ в «Сертификаты УЦ» "
                "или (временно) TrustServerCertificate=yes")
    return t[:500]


@contextmanager
def connect(dsn: str | None = None) -> Iterator:
    import pyodbc

    conn = pyodbc.connect(dsn or get_settings().pbirs_sql_dsn, timeout=10, readonly=True)
    try:
        yield conn
    finally:
        conn.close()


def _rows(cursor) -> list[dict]:
    cols = [c[0] for c in cursor.description]
    return [dict(zip(cols, row)) for row in cursor.fetchall()]


def items_with_acl(dsn: str | None = None) -> list[dict]:
    with connect(dsn) as conn:
        cur = conn.cursor()
        cur.execute(SQL_ITEMS_ACL)
        return _rows(cur)


def executions_since(since: datetime, limit: int = 20000, dsn: str | None = None) -> list[dict]:
    with connect(dsn) as conn:
        cur = conn.cursor()
        cur.execute(SQL_EXECUTIONS, limit, since)
        return _rows(cur)
