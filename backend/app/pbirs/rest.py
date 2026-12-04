"""Клиент REST API Power BI Report Server v2.0 (Windows-аутентификация: Kerberos или NTLM)."""
from __future__ import annotations

import time
from typing import Any

import httpx


def _tls_context(extra: str):
    from ..tls import context

    return context(extra)


def _auth(cfg):
    if cfg.auth == "kerberos":
        from httpx_gssapi import OPTIONAL, HTTPSPNEGOAuth  # keytab: KRB5_CLIENT_KTNAME

        return HTTPSPNEGOAuth(mutual_authentication=OPTIONAL)
    if cfg.auth == "ntlm":
        from httpx_ntlm import HttpNtlmAuth

        return HttpNtlmAuth(cfg.username, cfg.password)
    return None


class PbirsClient:
    def __init__(self, transport: httpx.BaseTransport | None = None, server=None):
        from .servers import default_config

        cfg = server or default_config()
        self.server = cfg
        self.base = cfg.url.rstrip("/")
        kwargs: dict[str, Any] = {"timeout": 30, "verify": _tls_context(cfg.ca_file),
                                  "headers": {"Accept": "application/json"}}
        if transport is not None:
            kwargs["transport"] = transport
        else:
            kwargs["auth"] = _auth(cfg)
        self.http = httpx.Client(**kwargs)

    def close(self) -> None:
        self.http.close()

    def api(self, path: str, **params) -> Any:
        r = self.http.get(f"{self.base}/reports/api/v2.0/{path.lstrip('/')}", params=params or None)
        r.raise_for_status()
        return r.json()

    def list(self, path: str, page: int = 500) -> list[dict]:
        """Коллекция OData целиком, постранично ($top/$skip)."""
        out: list[dict] = []
        skip = 0
        while True:
            chunk = self.api(path, **{"$top": page, "$skip": skip}).get("value", [])
            out.extend(chunk)
            if len(chunk) < page:
                return out
            skip += page

    def get_all(self, path: str, page: int = 500) -> list[dict]:
        """Коллекция целиком: постранично, а если сервер не принимает $top/$skip (400/405) — одним запросом."""
        try:
            return self.list(path, page)
        except httpx.HTTPStatusError as e:
            if e.response.status_code not in (400, 405, 501):
                raise
        return self.api(path).get("value", [])

    def probe(self, target: str) -> tuple[bool, int, str]:
        """Проверка доступности: (ok, задержка мс, ошибка)."""
        urls = {
            "api": f"{self.base}/reports/api/v2.0/System",
            "portal": f"{self.base}/reports/",
            "reportserver": f"{self.base}/ReportServer",
        }
        t = time.perf_counter()
        try:
            r = self.http.get(urls[target])
            ms = int((time.perf_counter() - t) * 1000)
            if r.status_code >= 400:
                return False, ms, f"HTTP {r.status_code}"
            return True, ms, ""
        except httpx.HTTPError as e:
            return False, int((time.perf_counter() - t) * 1000), type(e).__name__ + ": " + str(e)[:300]
