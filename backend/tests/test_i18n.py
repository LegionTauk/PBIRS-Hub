"""Каждая русская строка интерфейса и ответов API должна иметь английский перевод."""
import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CYR = re.compile(r"[А-Яа-яЁё]")


def test_backend_strings_have_english():
    from app.i18n.extract import strings

    app = ROOT / "backend" / "app"
    en = json.loads((app / "i18n" / "en.json").read_text("utf-8"))
    skip = set(json.loads((app / "i18n" / "untranslated.json").read_text("utf-8")))
    missing = {s: w for s, w in strings(app).items() if s not in en and s not in skip and "manage.py" not in w}
    assert not missing, "Нет перевода в backend/app/i18n/en.json:\n" + "\n".join(f"{w}: {s}" for s, w in missing.items())


def test_frontend_strings_have_english():
    src = ROOT / "frontend" / "src"
    if not src.exists():
        return
    en = json.loads((src / "i18n" / "en.json").read_text("utf-8"))
    call = re.compile(r'\btr\(("(?:[^"\\]|\\.)*")')
    missing, bare = [], []
    for f in sorted(src.rglob("*.tsx")) + sorted(src.rglob("*.ts")):
        if f.name == "i18n.ts":
            continue
        for no, line in enumerate(f.read_text("utf-8").splitlines(), 1):
            code = re.sub(r"(?<![:\w])//.*$|/\*.*?\*/|\{/\*.*?\*/\}", "", line)
            for m in call.finditer(code):
                key = json.loads(m.group(1))
                if key not in en:
                    missing.append(f"{f.name}:{no}: {key}")
            if CYR.search(call.sub("", code)):
                bare.append(f"{f.name}:{no}: {line.strip()[:120]}")
    assert not missing, "Нет перевода в frontend/src/i18n/en.json:\n" + "\n".join(missing)
    assert not bare, "Русский текст без tr():\n" + "\n".join(bare)


def test_translator_keeps_data_and_fills_templates():
    from app.i18n import translate, walk

    assert translate("Медленный отчёт: в среднем 12.0 с, 95% — до 30.1 с") == "Slow report: 12.0 s on average, 95% within 30.1 s"
    out = walk({"path": "/Финансы/Подписки", "title": "Не обновляются данные", "user": "CORP\\иванов"})
    assert out == {"path": "/Финансы/Подписки", "title": "Data is not refreshing", "user": "CORP\\иванов"}
