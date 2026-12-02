"""Выгрузка в Excel (.xlsx): несколько листов, заголовки, автофильтр, закреплённая шапка, защита от формул."""
from __future__ import annotations

import io
from datetime import UTC, datetime
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill
from openpyxl.utils import get_column_letter

MAX_ROWS = 200_000
_HEAD = Font(bold=True, color="FFFFFF")
_FILL = PatternFill("solid", fgColor="2F6FDE")


def zone(name: str) -> ZoneInfo | None:
    try:
        return ZoneInfo(name) if name and len(name) < 64 else None
    except (ZoneInfoNotFoundError, ValueError):
        return None


def _cell(v, tz: ZoneInfo | None = None):
    if isinstance(v, datetime):
        if tz is not None:
            v = (v if v.tzinfo else v.replace(tzinfo=UTC)).astimezone(tz)
        return v.replace(tzinfo=None)  # Excel не хранит пояс: он указан в заголовке столбца
    if isinstance(v, str):
        v = v[:32000]
        if v[:1] in ("=", "+", "-", "@", "\t", "\r"):
            return "'" + v  # не даём строке стать формулой
    if isinstance(v, (list, dict)):
        return str(v)
    return v


# Столбцы с текстами хаба (их переводим на английский); в остальных — данные: пути, логины, сообщения журналов.
TEXT_COLUMNS = {"Тип ошибки", "Что значит", "Что делать", "Причина", "Вывод", "Что сделать", "Раздел", "Важность",
                "Проблема", "Подробности", "Тип", "Частая ошибка", "Рекомендации"}


def build(sheets: list[tuple[str, list[str], list[list]]], tz: str = "") -> bytes:
    """sheets: [(имя листа, заголовки, строки)]. tz — часовой пояс пользователя для дат (иначе UTC)."""
    from .i18n import LANG, tr

    en = LANG.get() == "en"
    z = zone(tz)
    wb = Workbook()
    wb.remove(wb.active)
    for name, headers, rows in sheets:
        ws = wb.create_sheet(tr(name)[:31])
        text_cols = {j for j, h in enumerate(headers) if h in TEXT_COLUMNS} if en else set()
        date_cols = {j for r in rows[:50] for j, v in enumerate(r) if isinstance(v, datetime)}
        headers = [tr(h) for h in headers]
        if z is not None:
            headers = [h.replace("(UTC)", f"({tz})") for h in headers]
        ws.append(headers)
        for c in ws[1]:
            c.font, c.fill = _HEAD, _FILL
        widths = [len(h) for h in headers]
        for i, r in enumerate(rows):
            if i >= MAX_ROWS:
                ws.append([tr(f"… обрезано: показаны первые {MAX_ROWS} строк, уточните фильтр")])
                break
            vals = [_cell(tr(v) if j in text_cols and isinstance(v, str) else v, z) for j, v in enumerate(r)]
            ws.append(vals)
            if i < 500:
                for j, v in enumerate(vals):
                    widths[j] = max(widths[j], min(len(str(v)) if v is not None else 0, 60))
        for j, w in enumerate(widths, 1):
            ws.column_dimensions[get_column_letter(j)].width = w + 2
            if j - 1 in date_cols:
                for col in ws.iter_cols(min_col=j, max_col=j, min_row=2):
                    for c in col:
                        c.number_format = "yyyy-mm-dd hh:mm:ss" if en else "dd.mm.yyyy hh:mm:ss"
        ws.freeze_panes = "A2"
        if rows:
            ws.auto_filter.ref = ws.dimensions
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()
