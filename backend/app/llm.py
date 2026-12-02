"""Анализ через LLM по цепочке: внутренняя (OpenAI-совместимая) → запасная (Anthropic или OpenAI-совместимая).

Если ни одна не настроена или не ответила, вызывающий код показывает вывод по правилам (без LLM)."""
from __future__ import annotations

import re
from dataclasses import dataclass, field

import httpx

from .config import get_settings
from .tls import context as tls_context

DEFAULT_URLS = {"anthropic": "https://api.anthropic.com", "openai": "https://api.openai.com/v1"}
DEFAULT_MODELS = {"anthropic": "claude-opus-5-5", "openai": ""}


class LlmUnavailable(Exception):
    def __init__(self, reasons: list[str]):
        super().__init__("; ".join(reasons))
        self.reasons = reasons


@dataclass
class Provider:
    name: str  # internal | fallback
    kind: str  # openai | anthropic
    base_url: str
    api_key: str
    model: str
    external: bool = False
    mask: bool = False


def providers() -> tuple[list[Provider], list[str]]:
    """Настроенные провайдеры по порядку и причины, по которым остальные пропущены."""
    s = get_settings()
    out: list[Provider] = []
    skipped: list[str] = []
    if s.llm_enabled and s.llm_default_model:
        out.append(Provider("internal", "openai", s.llm_base_url, s.llm_api_key, s.llm_default_model))
    else:
        skipped.append("внутренняя LLM не настроена")
    if s.llm_fallback_enabled:
        kind = s.llm_fallback_provider
        model = s.llm_fallback_model or DEFAULT_MODELS.get(kind, "")
        if not model:
            skipped.append("у запасной LLM не указана модель")
        elif not s.llm_fallback_api_key and not s.llm_fallback_base_url:
            skipped.append("у запасной LLM не указан API-ключ")
        else:
            out.append(Provider("fallback", kind, s.llm_fallback_base_url or DEFAULT_URLS[kind],
                                s.llm_fallback_api_key, model, external=True, mask=s.llm_fallback_mask))
    return out, skipped


# --------------------------------------------------------------------------- маскирование
_PATTERNS = [
    ("user", re.compile(r"\b[A-Z][A-Z0-9-]{1,15}\\{1,2}[\w.$-]{1,64}")),  # ДОМЕН\логин
    ("email", re.compile(r"\b[\w.+-]+@[\w-]+(?:\.[\w-]+)+\b")),
    ("url", re.compile(r"\bhttps?://[^\s\"'<>]+")),
    ("ip", re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b")),
    ("host", re.compile(r"\b[a-z0-9][a-z0-9-]*(?:\.[a-z0-9-]+)*\.(?:local|corp|lan|internal|intra|ru|com|net|org)\b", re.I)),
]


@dataclass
class Masker:
    """Заменяет логины, почту, адреса и имена серверов метками; в ответе меняет метки обратно."""
    names: list[str] = field(default_factory=list)
    table: dict[str, str] = field(default_factory=dict)

    def _label(self, kind: str, value: str) -> str:
        value = value.replace("\\\\", "\\")  # ДОМЕН\\логин внутри JSON → ДОМЕН\логин
        for k, v in self.table.items():
            if v == value:
                return k
        label = f"<{kind}{sum(k.startswith('<' + kind) for k in self.table) + 1}>"
        self.table[label] = value
        return label

    def mask(self, text: str) -> str:
        names = {n for n in self.names if n and len(n) >= 3}
        names |= {n.rsplit("\\", 1)[1] for n in names if "\\" in n and len(n.rsplit("\\", 1)[1]) >= 4}  # логин без домена
        names |= {n.replace("\\", "\\\\") for n in names}  # как они выглядят внутри JSON
        for n in sorted(names, key=len, reverse=True):
            text = re.sub(r"(?<![\w\\])" + re.escape(n) + r"(?!\w)", lambda m: self._label("user", m.group(0)), text, flags=re.I)
        for kind, rx in _PATTERNS:
            text = rx.sub(lambda m, kind=kind: m.group(0) if m.group(0) in self.table else self._label(kind, m.group(0)),
                          text)
        return text

    def unmask(self, text: str) -> str:
        for label, value in sorted(self.table.items(), key=lambda kv: -len(kv[0])):
            text = text.replace(label, value)
        return text


# --------------------------------------------------------------------------- вызов
def _call(p: Provider, prompt: str, user: str, timeout: float) -> str:
    if p.kind == "anthropic":
        return _call_anthropic(p, prompt, timeout)
    r = httpx.post(f"{p.base_url.rstrip('/')}/chat/completions", timeout=timeout, verify=tls_context(),
                   headers={"Authorization": f"Bearer {p.api_key}"} if p.api_key else {},
                   json={"model": p.model, "user": user if not p.external else "pbirs-hub",
                         "messages": [{"role": "user", "content": prompt}]})
    r.raise_for_status()
    return r.json()["choices"][0]["message"]["content"]


def _call_anthropic(p: Provider, prompt: str, timeout: float) -> str:
    import anthropic

    client = anthropic.Anthropic(api_key=p.api_key or None, base_url=p.base_url or None, timeout=timeout,
                                 max_retries=1, http_client=anthropic.DefaultHttpxClient(verify=tls_context()))
    msg = client.messages.create(model=p.model, max_tokens=16000,
                                 messages=[{"role": "user", "content": prompt}])
    if msg.stop_reason == "refusal":
        raise ValueError("модель отказалась отвечать")
    text = "".join(b.text for b in msg.content if b.type == "text").strip()
    if not text:
        raise ValueError("пустой ответ")
    return text


def complete(prompt: str, user: str, sensitive: list[str] | None = None) -> dict:
    """Ответ первой сработавшей LLM: {text, model, provider, masked}. Иначе LlmUnavailable с причинами."""
    s = get_settings()
    chain, reasons = providers()
    for p in chain:
        masker = Masker(names=list(sensitive or [])) if p.mask else None
        try:
            text = _call(p, masker.mask(prompt) if masker else prompt, user, min(s.llm_timeout_seconds, 180))
        except Exception as e:  # noqa: BLE001  сеть, HTTP, ответ не того формата, ошибки SDK
            label = "внутренняя LLM" if p.name == "internal" else "запасная LLM"
            reasons.append(f"{label} ({p.model}) не ответила: {type(e).__name__}: {str(e)[:200]}")
            continue
        return {"text": masker.unmask(text) if masker else text, "model": p.model, "provider": p.name,
                "external": p.external, "masked": bool(masker), "skipped": reasons}
    raise LlmUnavailable(reasons)
