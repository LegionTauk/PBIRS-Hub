"""Разбор текстов ошибок (журналы PBIRS, сообщения обновлений и подписок): вероятная причина и что делать."""
from __future__ import annotations

import re
from collections import Counter
from datetime import datetime, timedelta

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from ..models import LogEvent

# (шаблон, ключ, причина, что делать). Порядок важен: первые — точнее.
RULES: list[tuple[str, str, str, str]] = [
    (r"login failed for user|ошибка входа пользователя", "db_login",
     "Источник данных отклонил логин: неверный пароль, истёк пароль учётной записи или у неё нет доступа к базе.",
     "Обновите учётные данные в источнике данных отчёта; проверьте, не истёк ли пароль сервисной учётки и есть ли у неё доступ к базе."),
    (r"credentials.*(invalid|incorrect)|учетные данные.*недопустим|invalid_grant|the credentials provided", "credentials",
     "Сохранённые учётные данные источника недействительны.",
     "Откройте «Управление» отчёта → «Источники данных» и сохраните актуальные учётные данные, затем проверьте подключение."),
    (r"a network-related|server was not found|could not open a connection|no such host|name or service not known|"
     r"actively refused|unable to connect|не удается подключиться|сетевая ошибка", "network",
     "Сервер отчётов не может достучаться до сервера источника данных (сеть, DNS, межсетевой экран или источник выключен).",
     "Проверьте с сервера PBIRS доступ к серверу источника по имени и порту; убедитесь, что источник работает."),
    (r"connection (was )?(closed|reset|terminated|aborted)|forcibly closed|соединение.*(закрыт|разорван|прерван)",
     "conn_closed",
     "Источник данных разорвал соединение во время обновления: обрыв сети, перезапуск или перегрузка источника, "
     "тайм‑аут или лимит запросов на его стороне.",
     "Проверьте журнал источника и сеть между PBIRS и источником в момент обновления; уменьшите объём запроса "
     "(фильтры, инкрементальное обновление) или перенесите обновление на время меньшей нагрузки; для API‑источников "
     "проверьте лимиты и тайм‑ауты."),
    (r"timeout expired|timed out|query timeout|время ожидания.*истекло|execution timeout", "timeout",
     "Запрос к источнику не уложился в тайм‑аут.",
     "Ускорьте запрос (фильтры, индексы, агрегаты, инкрементальное обновление) или увеличьте тайм‑аут; проверьте нагрузку на источник в это время."),
    (r"deadlock|взаимоблокировк", "deadlock",
     "Запрос к источнику был выбран жертвой взаимоблокировки.",
     "Перенесите обновление на время меньшей нагрузки или используйте чтение без блокировок (snapshot/readonly реплика)."),
    (r"out ?of ?memory|insufficient memory|not enough memory|недостаточно памяти|memory error", "memory",
     "Не хватило памяти при обработке или обновлении модели.",
     "Уменьшите модель (лишние столбцы, высокая кардинальность, история), разнесите обновления по времени, добавьте памяти серверу."),
    (r"(column|столб).*(not found|was not found|не найден)|the column '.*' of the table wasn't found", "schema_column",
     "В источнике изменилась структура: столбец, на который ссылается отчёт, переименован или удалён.",
     "Сверьте запрос/шаги Power Query со структурой источника и обновите отчёт в Power BI Desktop."),
    (r"invalid object name|table .* (does not exist|not found)|недопустимое имя объекта", "schema_table",
     "Таблица или представление в источнике не найдены (переименованы, удалены или нет прав).",
     "Проверьте, что объект существует и у учётки источника есть право SELECT на него."),
    (r"permission was denied|access is denied|отказано в (доступе|разрешении)|not authorized|rsaccessdenied", "access",
     "Недостаточно прав: у учётной записи источника или пользователя нет доступа.",
     "Выдайте нужные права в источнике данных или роль на отчёт/папку в PBIRS."),
    (r"expression\.error|dataformat\.error|we couldn't convert|не удалось преобразовать|conversion failed", "data_format",
     "Ошибка преобразования данных в Power Query: в источнике появились значения неожиданного типа или формата.",
     "Найдите строки с некорректными значениями в источнике или добавьте обработку ошибок в шагах Power Query."),
    (r"key didn't match any rows|ключ не соответствует ни одной строке", "pq_key",
     "Power Query не нашёл ожидаемый объект в источнике (лист, таблицу, файл).",
     "Проверьте, что в источнике есть лист/таблица/файл с ожидаемым именем."),
    (r"could not find (a part of )?the (file|path)|file not found|не удается найти (файл|путь)|unc path", "file",
     "Файл‑источник не найден или недоступен по указанному пути.",
     "Проверьте путь к файлу (лучше UNC‑путь, а не диск) и права сервисной учётки PBIRS на папку."),
    (r"gateway|шлюз", "gateway",
     "Отчёт использует источник, которому нужен шлюз; PBIRS шлюзы не поддерживает.",
     "Подключите источник напрямую с сервера PBIRS."),
    (r"not supported.*(scheduled refresh|запланирован)|data source kind is not supported|не поддерживается", "unsupported",
     "Источник или режим подключения не поддерживает плановое обновление в PBIRS.",
     "Используйте поддерживаемый источник или DirectQuery; список поддерживаемых источников — в документации PBIRS."),
    (r"mashup|microsoft\.mashup", "mashup",
     "Ошибка в движке Power Query (Mashup) при обновлении данных.",
     "Откройте отчёт в Power BI Desktop для Report Server той же версии и выполните обновление — там будет полный текст ошибки."),
    (r"rsreportserverdatabase|reportserver database|reportservertempdb", "rs_db",
     "Сервер отчётов не может работать со своей базой ReportServer.",
     "Проверьте SQL Server с базой ReportServer: доступность, место на диске, журнал транзакций."),
    (r"smtp|mailbox|почтов", "smtp",
     "Ошибка отправки почты при доставке подписки.",
     "Проверьте настройки SMTP в Report Server Configuration Manager и адреса получателей."),
    (r"thread was being aborted|operation was canceled|клиент разорвал|client disconnect", "cancel",
     "Операция прервана: пользователь закрыл отчёт или истекло время запроса страницы.",
     "Если таких много — отчёт грузится слишком долго; ускорьте его."),
]
_COMPILED = [(re.compile(p, re.I), k, c, a) for p, k, c, a in RULES]


def diagnose_text(text: str) -> dict | None:
    """Первое подходящее правило для текста ошибки."""
    if not text:
        return None
    for rx, key, cause, advice in _COMPILED:
        if rx.search(text):
            return {"key": key, "cause": cause, "advice": advice}
    return None


def summarize(texts: list[str]) -> list[dict]:
    """Причины по набору текстов, по убыванию частоты, с примером."""
    hits: Counter[str] = Counter()
    info: dict[str, dict] = {}
    for t in texts:
        d = diagnose_text(t)
        if d:
            hits[d["key"]] += 1
            info.setdefault(d["key"], {**d, "example": short(t)})
    return [{**info[k], "count": n} for k, n in hits.most_common()]


def short(text: str, n: int = 400) -> str:
    """Убрать стек и повторяющиеся пробелы, оставить суть сообщения."""
    t = re.split(r"\s+at\s+[A-Z][\w.]+\(|\r?\n\s*---", text or "")[0]
    t = re.sub(r"\s+", " ", t).strip()
    return t[:n] + ("…" if len(t) > n else "")


def related_logs(db: Session, path: str, times: list[datetime], window_s: int = 90, limit: int = 30) -> list[LogEvent]:
    """Строки журналов PBIRS рядом по времени с ошибками отчёта; упоминания самого отчёта — в первую очередь."""
    if not times:
        return []
    times = sorted(times)[-50:]  # последние ошибки
    w = timedelta(seconds=window_s)
    conds = [(LogEvent.ts >= t - w) & (LogEvent.ts <= t + w) for t in times]
    rows = db.scalars(select(LogEvent).where(or_(*conds)).order_by(LogEvent.ts.desc()).limit(500)).all()
    name = path.rsplit("/", 1)[-1].lower()
    rows.sort(key=lambda e: (path.lower() not in e.message.lower() and (not name or name not in e.message.lower()),
                             -e.ts.timestamp()))
    return rows[:limit]
