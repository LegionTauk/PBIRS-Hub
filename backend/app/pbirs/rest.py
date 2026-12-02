"""Клиент REST API Power BI Report Server v2.0 (Windows-аутентификация: Kerberos или NTLM)."""
from __future__ import annotations

import time
from typing import Any

import httpx

from ..config import get_settings


def _tls_context(extra: str):
    from ..tls import context

    return context(extra)


def _auth():
    s = get_settings()
    if s.pbirs_auth == "kerberos":
        from httpx_gssapi import OPTIONAL, HTTPSPNEGOAuth  # keytab: KRB5_CLIENT_KTNAME

        return HTTPSPNEGOAuth(mutual_authentication=OPTIONAL)
    if s.pbirs_auth == "ntlm":
        from httpx_ntlm import HttpNtlmAuth

        return HttpNtlmAuth(s.pbirs_username, s.pbirs_password)
    return None


class PbirsClient:
    def __init__(self, transport: httpx.BaseTransport | None = None):
        s = get_settings()
        self.base = s.pbirs_url.rstrip("/")
        kwargs: dict[str, Any] = {"timeout": 30, "verify": _tls_context(s.pbirs_ca_file),
                                  "headers": {"Accept": "application/json"}}
        if transport is not None:
            kwargs["transport"] = transport
        else:
            kwargs["auth"] = _auth()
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
