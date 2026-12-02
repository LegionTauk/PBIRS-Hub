"""Доверие TLS для всех исходящих подключений: системные корни (+ certs/ пакета) и сертификаты УЦ из админки.

Список из админки читается при каждом подключении (кэш по содержимому), так что изменения действуют без
перезапуска. Имя сервера проверяется всегда, «принять любой сертификат» не поддерживается.
"""
from __future__ import annotations

import hashlib
import os
import re
import ssl
from datetime import UTC, datetime
from functools import lru_cache

MAX_CERTS, MAX_BYTES = 20, 200 * 1024
_BEGIN = "-----BEGIN CERTIFICATE-----"


class PemError(ValueError):
    pass


def _system_bundle() -> str | None:
    for path in (os.environ.get("SSL_CERT_FILE"), ssl.get_default_verify_paths().cafile,
                 "/etc/ssl/certs/ca-certificates.crt"):
        if path and os.path.exists(path):
            return path
    return None


def parse_pem(text: str) -> list[dict]:
    """Проверка PEM из админки. Пустая строка — нет своих сертификатов. Ошибка — PemError с понятным текстом."""
    text = (text or "").strip()
    if not text:
        return []
    if len(text.encode()) > MAX_BYTES:
        raise PemError("Больше 200 КБ: оставьте только корневые и промежуточные сертификаты УЦ")
    if "PRIVATE KEY" in text:
        raise PemError("Вставлен закрытый ключ. Нужны только сертификаты УЦ (BEGIN CERTIFICATE), ключ уберите")
    if _BEGIN not in text:
        raise PemError("Нет блока -----BEGIN CERTIFICATE-----. Если файл в формате DER: "
                       "openssl x509 -inform der -in ca.cer -out ca.pem")
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes

    blocks = re.findall(r"-----BEGIN CERTIFICATE-----.+?-----END CERTIFICATE-----", text, flags=re.S)
    if not blocks:
        raise PemError("PEM не разбирается: нет парного -----END CERTIFICATE-----")
    if len(blocks) > MAX_CERTS:
        raise PemError(f"Больше {MAX_CERTS} сертификатов")
    out = []
    now = datetime.now(UTC)
    for i, b in enumerate(blocks, 1):
        try:
            c = x509.load_pem_x509_certificate(b.encode())
        except Exception as e:  # noqa: BLE001
            raise PemError(f"Сертификат №{i} не разбирается: {e}") from e
        try:
            bc = c.extensions.get_extension_for_class(x509.BasicConstraints).value.ca
        except x509.ExtensionNotFound:
            bc = False
        left = (c.not_valid_after_utc - now).days
        out.append({
            "subject": c.subject.rfc4514_string(),
            "issuer": c.issuer.rfc4514_string(),
            "not_after": c.not_valid_after_utc.isoformat(),
            "is_ca": bc,
            "fingerprint": c.fingerprint(hashes.SHA256()).hex(":").upper(),
            "expired": left < 0,
            "expires_soon": 0 <= left < 30,
            "days_left": left,
        })
    try:
        ssl.create_default_context().load_verify_locations(cadata="\n".join(blocks))
    except ssl.SSLError as e:
        raise PemError(f"PEM не принимается библиотекой TLS: {e}") from e
    return out


def _current_pem() -> str:
    from .config import get_settings

    return get_settings().corp_ca_pem or ""


@lru_cache(maxsize=16)
def _context(pem_hash: str, pem: str, extra_file: str) -> ssl.SSLContext:
    ctx = ssl.create_default_context(cafile=_system_bundle())
    if extra_file and os.path.exists(extra_file):
        ctx.load_verify_locations(cafile=extra_file)
    if pem.strip():
        ctx.load_verify_locations(cadata=pem)
    ctx.check_hostname = True
    ctx.verify_mode = ssl.CERT_REQUIRED
    return ctx


def context(extra_file: str = "") -> ssl.SSLContext:
    """SSLContext для httpx/smtplib: системные корни + certs/ + сертификаты УЦ из админки."""
    pem = _current_pem()
    try:
        parse_pem(pem)
    except PemError:
        pem = ""  # испорченное значение не должно ломать всё: работаем на системном доверии
    return _context(hashlib.sha256(pem.encode()).hexdigest(), pem, extra_file or "")


def ldap_tls(extra_file: str = ""):
    from ldap3 import Tls

    pem = _current_pem()
    try:
        parse_pem(pem)
    except PemError:
        pem = ""
    return Tls(validate=ssl.CERT_REQUIRED, version=ssl.PROTOCOL_TLS_CLIENT,
               ca_certs_file=extra_file or _system_bundle(), ca_certs_data=pem or None)


def humanize(e: BaseException) -> str:
    """Ошибка TLS человеческим языком, исходная — в скобках."""
    raw = f"{type(e).__name__}: {e}"
    low = raw.lower()
    if "certificate_verify_failed" in low or "certificate verify failed" in low or "hostname mismatch" in low \
            or "doesn't match" in low or "not valid for" in low or "self-signed" in low or "self signed" in low:
        return ("Сертификат сервера не доверен или выпущен на другое имя: добавьте корневой сертификат УЦ в "
                "«Сертификаты УЦ» (или в certs/) либо укажите адрес как в сертификате (DNS-имя, а не IP) "
                f"({raw[:300]})")
    if "wrong version number" in low or "unknown protocol" in low:
        return f"Сервер не говорит TLS на этом порту: проверьте схему (https/ldaps) и порт ({raw[:300]})"
    return raw[:500]
