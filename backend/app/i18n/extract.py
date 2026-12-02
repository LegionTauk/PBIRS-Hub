"""Русские строки бэкенда: константы и шаблоны f-строк ({0}, {1}…), без докстрингов, логов и SQL.

Используется тестом: каждая такая строка должна быть в en.json или в untranslated.json (регулярные выражения,
ключи данных для LLM, консольные команды)."""
from __future__ import annotations

import ast
import re
from pathlib import Path

CYR = re.compile(r"[А-Яа-яЁё]")
_SKIP_CALLS = ("debug", "info", "warning", "error", "exception", "execute")


def strings(root: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    for f in sorted(root.rglob("*.py")):
        tree = ast.parse(f.read_text("utf-8"))
        skip: set[int] = set()
        for n in ast.walk(tree):
            if isinstance(n, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and n.body \
                    and isinstance(n.body[0], ast.Expr) and isinstance(n.body[0].value, ast.Constant):
                skip.add(id(n.body[0].value))
            if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr in _SKIP_CALLS:
                skip.update(id(a) for a in ast.walk(n))
            if isinstance(n, ast.JoinedStr):
                skip.update(id(v) for v in n.values if isinstance(v, ast.Constant))
        for n in ast.walk(tree):
            if id(n) in skip:
                continue
            s = None
            if isinstance(n, ast.Constant) and isinstance(n.value, str):
                s = n.value
            elif isinstance(n, ast.JoinedStr):
                s, i = "", 0
                for v in n.values:
                    if isinstance(v, ast.Constant):
                        s += v.value
                    else:
                        s += "{%d}" % i
                        i += 1
            if s is not None:
                s = s.strip("\n")
                if s and CYR.search(s):
                    out.setdefault(s, f"{f.relative_to(root.parent)}:{n.lineno}")
    return out
