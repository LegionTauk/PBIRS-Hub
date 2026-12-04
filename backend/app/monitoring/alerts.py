"""Оповещения: одно открытое оповещение на ключ, повтор уведомления не чаще alert_repeat_minutes."""
from __future__ import annotations

import logging
import smtplib
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..config import get_settings
from ..models import Alert, utcnow

log = logging.getLogger(__name__)


def _aware(dt: datetime | None) -> datetime | None:
    if dt is not None and dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt


def raise_alert(db: Session, key: str, kind: str, severity: str, message: str, item_path: str = "",
                notify: bool = True, server: str = "default") -> Alert:
    a = db.scalar(select(Alert).where(Alert.key == key, Alert.resolved.is_(False)))
    now = utcnow()
    if a is None:
        a = Alert(key=key, kind=kind, severity=severity, message=message, item_path=item_path,
                  first_at=now, last_at=now, server=server)
        db.add(a)
    else:
        a.last_at, a.message, a.severity = now, message, severity
    repeat = timedelta(minutes=get_settings().alert_repeat_minutes)
    if notify and (a.notified_at is None or now - _aware(a.notified_at) >= repeat):
        a.notified_at = now
        send(a)
    db.commit()
    return a


def resolve_alert(db: Session, key: str) -> bool:
    a = db.scalar(select(Alert).where(Alert.key == key, Alert.resolved.is_(False)))
    if a is None:
        return False
    a.resolved = True
    db.commit()
    return True


def _ctx():
    from ..tls import context

    return context()


def send(a: Alert) -> None:
    s = get_settings()
    subject = f"[PBIRS Hub] {a.severity.upper()}: {a.kind}"
    from ..i18n import tr

    lang = s.alert_language
    where = ""
    if a.server and a.server != "default":
        from ..db import session_scope
        from ..pbirs.servers import names

        with session_scope() as db:
            where = tr(f"Сервер PBIRS: {names(db).get(a.server, a.server)}\n", lang)
    body = tr(f"{tr(a.message, lang)}\n\nОбъект: {a.item_path or tr('сервер', lang)}\nВремя: {a.last_at:%Y-%m-%d %H:%M UTC}\n"
              f"{s.public_url}/alerts", lang)
    body = where + body
    if s.smtp_host and s.alert_emails:
        try:
            msg = EmailMessage()
            msg["Subject"], msg["From"], msg["To"] = subject, s.smtp_from, ", ".join(s.alert_emails)
            msg.set_content(body)
            with smtplib.SMTP(s.smtp_host, s.smtp_port, timeout=10) as smtp:
                from ..tls import context

                smtp.starttls(context=context())
                if s.smtp_user:
                    smtp.login(s.smtp_user, s.smtp_password)
                smtp.send_message(msg)
        except Exception as e:  # noqa: BLE001
            log.error("alert email failed: %s", e)
    if s.alert_webhook_url:
        try:
            httpx.post(s.alert_webhook_url, json={"text": f"{subject}\n{body}", "kind": a.kind,
                                                  "severity": a.severity, "item_path": a.item_path}, timeout=10,
                       verify=_ctx())
        except Exception as e:  # noqa: BLE001
            log.error("alert webhook failed: %s", e)
