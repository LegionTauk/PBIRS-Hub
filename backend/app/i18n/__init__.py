"""Английский для ответов API: ключ — русская строка или шаблон f-строки ({0}, {1}…), перевод — в en.json.

Переводятся строки в JSON-ответах (тексты анализа, рекомендации, подписи настроек, ошибки), когда браузер выбрал
английский (cookie hub_lang, заголовок X-Hub-Lang или Accept-Language). Пути отчётов, логины и тексты журналов
PBIRS не трогаются."""
from __future__ import annotations

import json
import re
from contextvars import ContextVar
from functools import lru_cache
from pathlib import Path

LANG: ContextVar[str] = ContextVar("hub_lang", default="ru")
CYR = re.compile(r"[А-Яа-яЁё]")
PH = re.compile(r"\{(\d+)\}")
# значения этих полей — данные, а не тексты хаба
SKIP_KEYS = {"path", "item_path", "parent", "folder", "user", "user_name", "username", "owner", "display_name", "name",
             "message", "example", "signature", "host", "server", "value", "values", "target", "q", "query", "users",
             "groups", "dn", "description", "recent", "script", "login", "email", "subject", "reason", "comment"}


def pick(cookie: str | None, header: str | None, accept: str | None) -> str:
    for v in (cookie, header):
        if v in ("ru", "en"):
            return v
    return "ru" if (accept or "").lower().lstrip().startswith("ru") or not accept else "en"


class _Tpl:
    def __init__(self, ru: str, en: str):
        self.en = en
        parts = PH.split(ru)  # [lit, n, lit, n, lit…]
        self.order = [int(n) for n in parts[1::2]]
        lits = parts[0::2]
        self.anchor = max(lits, key=len)
        self.weight = sum(len(x) for x in lits)
        body = ""
        for i, lit in enumerate(lits):
            body += re.escape(lit)
            if i < len(self.order):
                body += "(.+?)" if i < len(self.order) - 1 or lits[-1] else "(.+)"
        self.full = re.compile(body, re.S)
        self.search = re.compile(body, re.S) if self.weight >= 8 and lits[0] else None

    def fill(self, m: re.Match) -> str:
        vals = {n: translate(m.group(i + 1)) for i, n in enumerate(self.order)}
        return PH.sub(lambda x: vals.get(int(x.group(1)), x.group(0)), self.en)


@lru_cache
def _catalog() -> tuple[dict[str, str], list[_Tpl], list[tuple[str, str]]]:
    data: dict[str, str] = json.loads((Path(__file__).parent / "en.json").read_text("utf-8"))
    exact = {k: v for k, v in data.items() if not PH.search(k)}
    for k, v in list(exact.items()):  # «Источник данных».lower() в середине фразы
        exact.setdefault(k.lower(), v[:1].lower() + v[1:] if not v[:2].isupper() else v)
    tpls = sorted((_Tpl(k, v) for k, v in data.items() if PH.search(k)), key=lambda t: -t.weight)
    frags = sorted(((k, v) for k, v in data.items() if not PH.search(k) and len(k) >= 16 and " " in k.strip()),
                   key=lambda kv: -len(kv[0]))
    return exact, tpls, frags


@lru_cache(maxsize=50_000)
def translate(s: str) -> str:
    if not s or not CYR.search(s):
        return s
    exact, tpls, frags = _catalog()
    stripped = s.strip()
    if stripped in exact:
        return s.replace(stripped, exact[stripped])
    base = stripped[:-1] if stripped.endswith(".") else stripped  # «Совет с заглавной буквы.» из «совет с маленькой»
    low = base[:1].lower() + base[1:]
    if base != stripped or low != base:
        for k in (base, low):
            if k in exact:
                en = exact[k]
                en = en[:1].upper() + en[1:] if base[:1].isupper() else en
                return s.replace(stripped, en + ("." if base != stripped and not en.endswith(".") else ""))
    out = s
    for ru, en in frags:  # целые предложения внутри составного текста — до шаблонов, чтобы не путать подстановки
        if ru in out:
            out = out.replace(ru, en)
    if not CYR.search(out):
        return out
    for t in tpls:
        if t.anchor in out:
            m = t.full.fullmatch(out)
            if m:
                return t.fill(m)
    for t in tpls:
        if t.search and t.anchor in out:
            out = t.search.sub(t.fill, out)
    return out


def walk(v, key: str = ""):
    if isinstance(v, str):
        return v if key in SKIP_KEYS or v.startswith(("/", "\\")) else translate(v)
    if isinstance(v, list):
        return [walk(x, key) for x in v]
    if isinstance(v, dict):
        return {k: walk(x, k) for k, x in v.items()}
    return v


def tr(s: str, lang: str | None = None) -> str:
    """Перевод для текстов вне ответов API (Excel, письма)."""
    return translate(s) if (lang or LANG.get()) == "en" else s
