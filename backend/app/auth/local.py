"""Локальные учётные записи хаба: первый вход после установки и аварийный доступ, когда Keycloak/AD недоступны."""
from __future__ import annotations

import base64
import hashlib
import hmac
import logging
import secrets

from sqlalchemy.orm import Session

from ..models import LocalUser, utcnow

log = logging.getLogger(__name__)
ITERATIONS = 600_000  # PBKDF2-SHA256, рекомендация OWASP


def hash_password(password: str, iterations: int | None = None) -> str:
    iterations = iterations or ITERATIONS
    salt = secrets.token_bytes(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, iterations)
    b = base64.b64encode
    return f"pbkdf2_sha256${iterations}${b(salt).decode()}${b(dk).decode()}"


def verify_password(password: str, stored: str | None) -> bool:
    if not stored or not password or len(password) > 1024:
        return False
    try:
        parts = stored.split("$")
        if parts[0] == "pbkdf2_sha256":
            _, it, salt, dk = parts
            calc = hashlib.pbkdf2_hmac("sha256", password.encode(), base64.b64decode(salt), int(it))
        elif parts[0] == "scrypt":  # хеши версии 0.1
            _, n, r, p, salt, dk = parts
            calc = hashlib.scrypt(password.encode(), salt=base64.b64decode(salt), n=int(n), r=int(r), p=int(p),
                                  maxmem=64 * 1024 * 1024, dklen=len(base64.b64decode(dk)))
        else:
            return False
        return hmac.compare_digest(calc, base64.b64decode(dk))
    except Exception:  # noqa: BLE001
        return False


def needs_rehash(stored: str) -> bool:
    return not stored.startswith(f"pbkdf2_sha256${ITERATIONS}$")


_DUMMY = None


def dummy_verify(password: str) -> None:
    """Выравниваем время ответа для несуществующих логинов."""
    global _DUMMY
    if _DUMMY is None:
        _DUMMY = hash_password(secrets.token_urlsafe(16))
    verify_password(password, _DUMMY)


def min_length() -> int:
    from ..config import get_settings

    return max(8, get_settings().local_min_length)


def check_policy(password: str, username: str = "") -> str | None:
    n = min_length()
    if len(password) < n:
        return f"Пароль должен быть не короче {n} символов"
    if len(password) > 256:
        return "Пароль длиннее 256 символов"
    if username and username.lower() in password.lower():
        return "Пароль не должен содержать имя пользователя"
    classes = sum(bool(any(f(c) for c in password)) for f in (str.islower, str.isupper, str.isdigit))
    classes += any(not c.isalnum() for c in password)
    if classes < 3:
        return "Нужны минимум три вида символов из четырёх: строчные, заглавные, цифры, спецсимволы"
    return None


def authenticate(db: Session, username: str, password: str) -> LocalUser | None:
    user = db.get(LocalUser, username.strip().lower()) if username and len(username) <= 64 else None
    if user is None or not user.enabled or not user.password_hash:
        dummy_verify(password)
        return None
    if not verify_password(password, user.password_hash):
        return None
    if needs_rehash(user.password_hash):
        user.password_hash = hash_password(password)
    user.last_login = utcnow()
    db.commit()
    return user


def new_stamp() -> str:
    return secrets.token_hex(8)


def set_password(db: Session, user: LocalUser, password: str | None, must_change: bool) -> None:
    """Смена или удаление пароля: новая «печать», все прежние сессии учётки недействительны."""
    from . import sessions

    user.password_hash = hash_password(password) if password else None
    user.must_change = must_change if password else False
    user.stamp = new_stamp()
    db.commit()
    sessions.destroy_all_for(f"local:{user.username}")


def generate_password() -> str:
    """Временный пароль: 18 символов, все четыре вида символов (проходит политику)."""
    import string

    alphabet = string.ascii_letters + string.digits
    while True:
        core = "".join(secrets.choice(alphabet) for _ in range(16))
        p = core[:8] + secrets.choice("-_.!") + core[8:] + secrets.choice(string.digits)
        if any(c.islower() for c in p) and any(c.isupper() for c in p):
            return p


def has_admin(db: Session) -> bool:
    from ..models import LocalAdmin

    return db.query(LocalUser).count() > 0 or db.query(LocalAdmin).count() > 0


def bootstrap(db: Session, login: str = "admin", name: str = "", password: str = "") -> str | None:
    """Первый администратор, если в базе нет ни одного. Возвращает пароль (печатается один раз, в лог не пишется)."""
    if has_admin(db):
        return None
    password = password or generate_password()
    login = (login or "admin").strip().lower()
    db.add(LocalUser(username=login, password_hash=hash_password(password), display_name=name or "Администратор",
                     must_change=True, created_by="install", stamp=new_stamp()))
    db.commit()
    log.warning("Создан локальный администратор %s (временный пароль выдан при установке)", login)
    return password
