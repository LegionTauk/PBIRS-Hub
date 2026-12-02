"""Разбор выполнений отчётов: статистика времени, типы ошибок и подсказки, что с ними делать."""
from __future__ import annotations

from collections import Counter

OK_STATUS = "rsSuccess"

# Категории ошибок ExecutionLog3.Status: (категория, что значит, что делать)
CATEGORIES = {
    "data": "Источник данных",
    "timeout": "Тайм‑аут",
    "client": "Пользователь прервал",
    "params": "Параметры",
    "access": "Доступ",
    "render": "Рендеринг",
    "server": "Сервер отчётов",
    "other": "Прочее",
}

STATUS: dict[str, tuple[str, str, str]] = {
    "rsProcessingAborted": ("data", "Обработка отчёта прервана, чаще всего из‑за ошибки запроса к источнику данных.",
                            "Откройте отчёт и посмотрите текст ошибки; проверьте источник данных и его учётные данные."),
    "rsErrorOpeningConnection": ("data", "Не удалось подключиться к источнику данных.",
                                 "Проверьте доступность сервера источника, строку подключения и учётные данные."),
    "rsErrorExecutingCommand": ("data", "Запрос к источнику данных завершился ошибкой.",
                                "Проверьте запрос набора данных: изменилась схема, нет прав на объект или запрос слишком тяжёлый."),
    "rsInvalidDataSourceCredentialSetting": ("data", "Неверно настроены учётные данные источника.",
                                             "Исправьте учётные данные в свойствах источника данных отчёта."),
    "rsCredentialsNotSpecified": ("data", "Для источника не указаны учётные данные.",
                                  "Сохраните учётные данные в источнике (для подписок и обновлений это обязательно)."),
    "rsDataSourceNotFound": ("data", "Общий источник данных не найден.", "Переназначьте источник данных отчёта."),
    "rsDataSourceDisabled": ("data", "Источник данных выключен.", "Включите источник данных в его свойствах."),
    "rsCannotRetrieveModel": ("data", "Не удалось получить модель данных.", "Проверьте модель и источник данных."),
    "rsQueryTimeoutExceeded": ("timeout", "Запрос к источнику превысил тайм‑аут.",
                               "Ускорьте запрос (индексы, фильтры, агрегаты) или увеличьте тайм‑аут набора данных."),
    "rsExecutionTimeout": ("timeout", "Выполнение отчёта превысило тайм‑аут сервера.",
                           "Сократите объём данных или увеличьте тайм‑аут выполнения отчёта."),
    "rsHttpRuntimeClientDisconnectionError": ("client", "Пользователь закрыл отчёт или браузер до окончания загрузки.",
                                              "Обычно это не сбой; если таких много — отчёт грузится слишком долго."),
    "rsOperationCancelled": ("client", "Операция отменена.", "Если отмен много — отчёт слишком долгий."),
    "rsReportParameterValueNotSet": ("params", "Не задано значение параметра.",
                                     "Задайте значения по умолчанию или проверьте ссылки, которые открывают отчёт."),
    "rsInvalidReportParameter": ("params", "Недопустимое значение параметра.", "Проверьте допустимые значения параметров."),
    "rsParameterTypeMismatch": ("params", "Тип значения параметра не совпадает.", "Проверьте тип параметра и передаваемые значения."),
    "rsAccessDenied": ("access", "Недостаточно прав.", "Проверьте роли пользователя на папку или отчёт."),
    "rsItemNotFound": ("access", "Отчёт или ресурс не найден (удалён или перемещён).",
                       "Обновите ссылки и закладки на отчёт."),
    "rsRenderingExtensionNotFound": ("render", "Формат экспорта недоступен.", "Проверьте настройки форматов отрисовки."),
    "rsRenderingError": ("render", "Ошибка при формировании отчёта в выбранном формате.",
                         "Проверьте экспорт в этот формат; для Excel и PDF часто мешают слишком большие таблицы."),
    "rsReportServerDatabaseError": ("server", "Ошибка базы ReportServer.", "Проверьте SQL Server с базой ReportServer."),
    "rsInternalError": ("server", "Внутренняя ошибка сервера отчётов.", "Смотрите журналы PBIRS на сервере."),
    "rsOutOfMemory": ("server", "На сервере отчётов не хватило памяти.",
                      "Уменьшите объём данных отчёта или добавьте памяти серверу."),
    "rsReportNotReady": ("server", "Отчёт ещё не готов (снимок или кэш формируется).", "Повторите позже."),
}


def classify(status: str) -> dict:
    cat, meaning, advice = STATUS.get(status, ("other", "Код ошибки сервера отчётов.", "Посмотрите журнал PBIRS."))
    if status not in STATUS:
        low = status.lower()
        if "timeout" in low:
            cat = "timeout"
        elif "credential" in low or "datasource" in low or "connection" in low:
            cat = "data"
        elif "render" in low:
            cat = "render"
        elif "access" in low or "permission" in low:
            cat = "access"
    return {"status": status, "category": cat, "category_label": CATEGORIES[cat], "meaning": meaning,
            "advice": advice}


def percentile(values: list[int], q: float) -> int:
    if not values:
        return 0
    v = sorted(values)
    k = (len(v) - 1) * q
    lo, hi = int(k), min(int(k) + 1, len(v) - 1)
    return int(round(v[lo] + (v[hi] - v[lo]) * (k - lo)))


def duration_stats(durations: list[int]) -> dict:
    d = [x for x in durations if x is not None]
    if not d:
        return {"count": 0, "avg_ms": 0, "min_ms": 0, "max_ms": 0, "p50_ms": 0, "p95_ms": 0}
    return {"count": len(d), "avg_ms": int(sum(d) / len(d)), "min_ms": min(d), "max_ms": max(d),
            "p50_ms": percentile(d, 0.5), "p95_ms": percentile(d, 0.95)}


def analyze(rows: list[dict]) -> dict:
    """rows: выполнения одного отчёта (dict из _exec). Возвращает статистику, ошибки и выводы."""
    views = {r["execution_id"] for r in rows}
    ok_rows = [r for r in rows if r["status"] == OK_STATUS]
    err_rows = [r for r in rows if r["status"] != OK_STATUS]
    err_execs = {r["execution_id"] for r in err_rows}
    stats = duration_stats([r["duration_ms"] for r in ok_rows] or [r["duration_ms"] for r in rows])
    phases = {k: int(sum(r[k] for r in ok_rows) / len(ok_rows)) if ok_rows else 0
              for k in ("data_ms", "processing_ms", "rendering_ms")}

    by_status = Counter(r["status"] for r in err_rows)
    errors = []
    for status, n in by_status.most_common():
        sample = [r for r in err_rows if r["status"] == status]
        users = Counter(r["user"] for r in sample)
        fmts = Counter(r["format"] or r["action"] for r in sample)
        errors.append({**classify(status), "count": n,
                       "share": round(n / len(err_rows) * 100, 1),
                       "users": len(users), "top_users": [u for u, _ in users.most_common(3)],
                       "formats": [f for f, _ in fmts.most_common(3) if f],
                       "first": min(r["start"] for r in sample), "last": max(r["start"] for r in sample)})

    by_action: dict[str, list[int]] = {}
    for r in ok_rows:
        by_action.setdefault(r["action"] or "—", []).append(r["duration_ms"])
    actions = sorted(({"action": a, **duration_stats(v)} for a, v in by_action.items()),
                     key=lambda x: -x["count"])

    daily: dict[str, dict] = {}
    for r in rows:
        day = (r["start"] or "")[:10]
        b = daily.setdefault(day, {"day": day, "runs": 0, "errors": 0, "_d": []})
        b["runs"] += 1
        if r["status"] != OK_STATUS:
            b["errors"] += 1
        else:
            b["_d"].append(r["duration_ms"])
    trend = []
    for day in sorted(daily):
        b = daily[day]
        d = b.pop("_d")
        trend.append({**b, "avg_ms": int(sum(d) / len(d)) if d else 0, "max_ms": max(d) if d else 0})

    error_rate = round(len(err_execs) / len(views) * 100, 1) if views else 0.0
    return {
        "views": len(views), "runs": len(rows), "users": len({r["user"] for r in rows}),
        "duration": stats, "phases": phases, "error_rate": error_rate, "error_runs": len(err_rows),
        "errors": errors, "actions": actions, "trend": trend,
        "insights": insights(stats, phases, errors, error_rate, trend, len(err_rows)),
    }


def insights(stats: dict, phases: dict, errors: list[dict], error_rate: float, trend: list[dict],
             err_runs: int) -> list[dict]:
    out: list[dict] = []

    def add(level: str, text: str):
        out.append({"level": level, "text": text})

    if not stats["count"] and not err_runs:
        return [{"level": "info", "text": "За период отчёт не открывали."}]
    if error_rate >= 20:
        add("bad", f"Высокая доля ошибок: {error_rate}% просмотров завершились ошибкой.")
    elif error_rate >= 5:
        add("warn", f"Заметная доля ошибок: {error_rate}% просмотров.")
    real = [e for e in errors if e["category"] != "client"]
    if real:
        top = real[0]
        add("bad" if top["share"] >= 50 else "warn",
            f"Главная причина ошибок — {top['category_label'].lower()} ({top['status']}, {top['count']} раз): "
            f"{top['meaning']} {top['advice']}")
    client = sum(e["count"] for e in errors if e["category"] == "client")
    if client and client >= err_runs / 2:
        add("info", f"{client} ошибок — пользователи закрыли отчёт до загрузки; это признак долгой загрузки, а не сбоя.")
    total = sum(phases.values())
    if stats["p95_ms"] >= 30000:
        add("warn", f"Каждый двадцатый просмотр дольше {stats['p95_ms'] // 1000} с.")
    if total >= 3000:
        name, val = max(phases.items(), key=lambda kv: kv[1])
        share = round(val / total * 100)
        if share >= 60:
            where = {"data_ms": "получение данных из источника — оптимизируйте запросы или источник",
                     "processing_ms": "обработка на сервере отчётов — упростите вычисления, группировки, выражения",
                     "rendering_ms": "отрисовка — уменьшите число строк и страниц, тяжёлые визуальные элементы"}[name]
            add("warn", f"Больше всего времени ({share}%) уходит на {where}.")
    if stats["count"] >= 10 and stats["max_ms"] > 10 * max(stats["p50_ms"], 1) and stats["max_ms"] >= 10000:
        add("info", f"Есть разовые выбросы: максимум {stats['max_ms'] // 1000} с при медиане "
                    f"{stats['p50_ms'] / 1000:.1f} с — проверьте нагрузку на сервер в это время.")
    valid = [t for t in trend if t["avg_ms"]]
    if len(valid) >= 6:
        half = len(valid) // 2
        a = sum(t["avg_ms"] for t in valid[:half]) / half
        b = sum(t["avg_ms"] for t in valid[half:]) / (len(valid) - half)
        if a and b > a * 1.5 and b - a >= 1000:
            add("warn", f"Отчёт стал медленнее: среднее время выросло с {a / 1000:.1f} до {b / 1000:.1f} с.")
    if not out:
        add("good", "Отчёт работает стабильно: ошибок мало, время выполнения в норме.")
    return out

