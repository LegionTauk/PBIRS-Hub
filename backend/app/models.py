"""Таблицы хаба: зеркало AD, выдачи доступа, токены, аудит, данные мониторинга."""
from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import JSON, Boolean, DateTime, Float, ForeignKey, Index, Integer, LargeBinary, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from .db import Base


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


# ---------------------------------------------------------------- зеркало AD
class DirectoryUser(Base):
    __tablename__ = "directory_users"
    guid: Mapped[str] = mapped_column(String(36), primary_key=True)  # objectGUID
    dn: Mapped[str] = mapped_column(String(1024))
    sam: Mapped[str] = mapped_column(String(256), index=True)
    upn: Mapped[str] = mapped_column(String(256), default="", index=True)
    mail: Mapped[str] = mapped_column(String(256), default="", index=True)
    display_name: Mapped[str] = mapped_column(String(256), default="")
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    synced_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class DirectoryGroup(Base):
    __tablename__ = "directory_groups"
    name: Mapped[str] = mapped_column(String(256), primary_key=True)  # sAMAccountName группы
    dn: Mapped[str] = mapped_column(String(1024))
    guid: Mapped[str | None] = mapped_column(String(36), nullable=True)
    source: Mapped[str] = mapped_column(String(16), default="prefix")  # prefix | pbirs
    synced_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class DirectoryMembership(Base):
    """Транзитивное членство (с учётом вложенных групп)."""

    __tablename__ = "directory_memberships"
    user_guid: Mapped[str] = mapped_column(
        String(36), ForeignKey("directory_users.guid", ondelete="CASCADE"), primary_key=True
    )
    group_name: Mapped[str] = mapped_column(String(256), primary_key=True, index=True)


class SyncRun(Base):
    __tablename__ = "sync_runs"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    kind: Mapped[str] = mapped_column(String(32))  # ad | catalog
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    ok: Mapped[bool] = mapped_column(Boolean, default=False)
    stats: Mapped[dict] = mapped_column(JSON, default=dict)
    error: Mapped[str] = mapped_column(Text, default="")


# ---------------------------------------------------------------- доступ
class AccessGrant(Base):
    """Выдача роли «аналитик»: пользователю (user:<guid>) или группе AD (group:<name>)."""

    __tablename__ = "access_grants"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    principal: Mapped[str] = mapped_column(String(300), index=True)
    principal_label: Mapped[str] = mapped_column(String(300), default="")
    scope_paths: Mapped[list] = mapped_column(JSON, default=list)  # пусто = все папки, где есть права в PBIRS
    toolkit: Mapped[bool] = mapped_column(Boolean, default=True)  # доступ к набору .pbix и LLM-шлюзу
    note: Mapped[str] = mapped_column(Text, default="")
    created_by: Mapped[str] = mapped_column(String(256), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class LocalUser(Base):
    """Локальные учётные записи (администраторы). Первая создаётся при установке."""

    __tablename__ = "local_users"
    username: Mapped[str] = mapped_column(String(64), primary_key=True)
    password_hash: Mapped[str | None] = mapped_column(String(256), nullable=True)  # None = пароль удалён
    display_name: Mapped[str] = mapped_column(String(256), default="")
    stamp: Mapped[str] = mapped_column(String(32), default="")  # смена пароля → новые сессии, старые недействительны
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    must_change: Mapped[bool] = mapped_column(Boolean, default=True)
    created_by: Mapped[str] = mapped_column(String(256), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    last_login: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class SettingValue(Base):
    """Значения настроек из админки (поверх .env). Секреты зашифрованы."""

    __tablename__ = "setting_values"
    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[str] = mapped_column(Text)
    secret: Mapped[bool] = mapped_column(Boolean, default=False)
    updated_by: Mapped[str] = mapped_column(String(256), default="")
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class PolicyChange(Base):
    """Журнал изменений настроек: обоснование, было/стало, «четыре глаза», откат."""

    __tablename__ = "policy_changes"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)
    actor: Mapped[str] = mapped_column(String(256), default="")
    reason: Mapped[str] = mapped_column(Text, default="")
    keys: Mapped[list] = mapped_column(JSON, default=list)
    diff: Mapped[dict] = mapped_column(JSON, default=dict)  # {ключ: {old, new}}, секреты маской
    payload: Mapped[str] = mapped_column(Text, default="")  # зашифрованные настоящие значения (для применения и отката)
    status: Mapped[str] = mapped_column(String(16), default="applied")  # applied|pending|rejected|rolled_back|stale
    weakening: Mapped[bool] = mapped_column(Boolean, default=False)
    forced: Mapped[bool] = mapped_column(Boolean, default=False)
    decided_by: Mapped[str] = mapped_column(String(256), default="")
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class UserPhoto(Base):
    __tablename__ = "user_photos"
    sub: Mapped[str] = mapped_column(String(64), primary_key=True)  # objectGUID или local:<логин>
    data: Mapped[bytes] = mapped_column(LargeBinary)
    content_type: Mapped[str] = mapped_column(String(32))
    source: Mapped[str] = mapped_column(String(16))  # keycloak | ad
    sha256: Mapped[str] = mapped_column(String(64))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class LocalAdmin(Base):
    """Именные администраторы (local:admins)."""

    __tablename__ = "local_admins"
    user_guid: Mapped[str] = mapped_column(String(64), primary_key=True)
    username: Mapped[str] = mapped_column(String(256), default="")
    added_by: Mapped[str] = mapped_column(String(256), default="")
    added_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class ApiToken(Base):
    """Личные токены (для pbix-toolkit и LLM-шлюза) и токены агентов."""

    __tablename__ = "api_tokens"
    server: Mapped[str] = mapped_column(String(32), default="default", server_default="default")
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    kind: Mapped[str] = mapped_column(String(16))  # personal | agent
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    prefix: Mapped[str] = mapped_column(String(16))
    name: Mapped[str] = mapped_column(String(128), default="")
    owner_sub: Mapped[str] = mapped_column(String(64), default="")
    owner_name: Mapped[str] = mapped_column(String(256), default="")
    host: Mapped[str] = mapped_column(String(256), default="")  # для агентов
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    revoked: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class AuditLog(Base):
    __tablename__ = "audit_log"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)
    actor: Mapped[str] = mapped_column(String(256), default="")
    action: Mapped[str] = mapped_column(String(64), index=True)
    target: Mapped[str] = mapped_column(String(512), default="")
    details: Mapped[dict] = mapped_column(JSON, default=dict)
    ip: Mapped[str] = mapped_column(String(64), default="")
    prev_hash: Mapped[str] = mapped_column(String(64), default="")
    hash: Mapped[str] = mapped_column(String(64), default="")


class AuditHead(Base):
    """Голова цепочки хешей аудита (одна строка, блокируется на запись)."""

    __tablename__ = "audit_head"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    hash: Mapped[str] = mapped_column(String(64), default="")
    last_id: Mapped[int] = mapped_column(Integer, default=0)


# ---------------------------------------------------------------- каталог PBIRS
class CatalogItem(Base):
    __tablename__ = "pbirs_items"
    server: Mapped[str] = mapped_column(String(32), primary_key=True, default="default", server_default="default")
    item_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    path: Mapped[str] = mapped_column(String(850), index=True)
    name: Mapped[str] = mapped_column(String(425))
    type: Mapped[str] = mapped_column(String(32))
    modified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    synced_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class CatalogAcl(Base):
    """Действующие права PBIRS на элемент: кто (CORP\\name) и с какой ролью."""

    __tablename__ = "pbirs_acl"
    server: Mapped[str] = mapped_column(String(32), primary_key=True, default="default", server_default="default")
    item_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    principal: Mapped[str] = mapped_column(String(260), primary_key=True)  # как в PBIRS, нижний регистр
    role: Mapped[str] = mapped_column(String(260), primary_key=True)


Index("ix_pbirs_acl_principal", CatalogAcl.principal)


class PbirsServer(Base):
    """Дополнительные серверы PBIRS. Основной сервер (id «default») задаётся настройками pbirs_* в админке."""

    __tablename__ = "pbirs_servers"
    id: Mapped[str] = mapped_column(String(32), primary_key=True)  # латиница, цифры, дефис
    name: Mapped[str] = mapped_column(String(128))
    url: Mapped[str] = mapped_column(String(512))
    auth: Mapped[str] = mapped_column(String(16), default="kerberos")  # kerberos | ntlm | none
    username: Mapped[str] = mapped_column(String(256), default="")
    secrets: Mapped[str] = mapped_column(Text, default="")  # зашифровано: {"password": …, "sql_dsn": …}
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    created_by: Mapped[str] = mapped_column(String(256), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


# ---------------------------------------------------------------- мониторинг
class Execution(Base):
    """Копия строк ExecutionLog3."""

    __tablename__ = "executions"
    server: Mapped[str] = mapped_column(String(32), default="default", server_default="default", index=True)
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    execution_id: Mapped[str] = mapped_column(String(64), index=True)
    item_path: Mapped[str] = mapped_column(String(850), index=True)
    user_name: Mapped[str] = mapped_column(String(260), index=True)
    item_action: Mapped[str] = mapped_column(String(64))
    time_start: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    time_end: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    duration_ms: Mapped[int] = mapped_column(Integer, default=0)
    time_data_ms: Mapped[int] = mapped_column(Integer, default=0)
    time_processing_ms: Mapped[int] = mapped_column(Integer, default=0)
    time_rendering_ms: Mapped[int] = mapped_column(Integer, default=0)
    source: Mapped[str] = mapped_column(String(32), default="")
    status: Mapped[str] = mapped_column(String(64), default="")
    format: Mapped[str] = mapped_column(String(32), default="")
    byte_count: Mapped[int] = mapped_column(Integer, default=0)
    row_count: Mapped[int] = mapped_column(Integer, default=0)


class RefreshRun(Base):
    """История плановых обновлений Power BI-отчётов (CacheRefreshPlans/History)."""

    __tablename__ = "refresh_runs"
    server: Mapped[str] = mapped_column(String(32), primary_key=True, default="default", server_default="default")
    id: Mapped[str] = mapped_column(String(64), primary_key=True)  # plan_id:history_id
    plan_id: Mapped[str] = mapped_column(String(36), index=True)
    item_path: Mapped[str] = mapped_column(String(850), index=True)
    owner: Mapped[str] = mapped_column(String(260), default="")
    start_time: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True, index=True)
    end_time: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    status: Mapped[str] = mapped_column(String(128), default="")
    ok: Mapped[bool] = mapped_column(Boolean, default=True)
    message: Mapped[str] = mapped_column(Text, default="")
    # полный текст ошибки («Показать сведения об ошибке» в портале): SessionID и ошибки движка по строкам
    details: Mapped[str] = mapped_column(Text, default="")


class RefreshPlan(Base):
    __tablename__ = "refresh_plans"
    server: Mapped[str] = mapped_column(String(32), primary_key=True, default="default", server_default="default")
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    item_path: Mapped[str] = mapped_column(String(850), index=True)
    description: Mapped[str] = mapped_column(String(512), default="")
    owner: Mapped[str] = mapped_column(String(260), default="")
    schedule: Mapped[str] = mapped_column(String(512), default="")
    last_run: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_status: Mapped[str] = mapped_column(Text, default="")
    ok: Mapped[bool] = mapped_column(Boolean, default=True)


class Subscription(Base):
    __tablename__ = "subscriptions"
    server: Mapped[str] = mapped_column(String(32), primary_key=True, default="default", server_default="default")
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    item_path: Mapped[str] = mapped_column(String(850), index=True)
    description: Mapped[str] = mapped_column(String(512), default="")
    owner: Mapped[str] = mapped_column(String(260), default="")
    delivery: Mapped[str] = mapped_column(String(64), default="")
    schedule: Mapped[str] = mapped_column(String(512), default="")
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    last_run: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_status: Mapped[str] = mapped_column(Text, default="")
    ok: Mapped[bool] = mapped_column(Boolean, default=True)


class Probe(Base):
    __tablename__ = "probes"
    server: Mapped[str] = mapped_column(String(32), default="default", server_default="default", index=True)
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)
    target: Mapped[str] = mapped_column(String(64))
    ok: Mapped[bool] = mapped_column(Boolean)
    latency_ms: Mapped[int] = mapped_column(Integer, default=0)
    error: Mapped[str] = mapped_column(Text, default="")


class HostMetric(Base):
    __tablename__ = "host_metrics"
    server: Mapped[str] = mapped_column(String(32), default="default", server_default="default")
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    host: Mapped[str] = mapped_column(String(256), index=True)
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    name: Mapped[str] = mapped_column(String(128))
    value: Mapped[float] = mapped_column(Float)


class ServiceState(Base):
    __tablename__ = "service_states"
    server: Mapped[str] = mapped_column(String(32), default="default", server_default="default")
    host: Mapped[str] = mapped_column(String(256), primary_key=True)
    service: Mapped[str] = mapped_column(String(128), primary_key=True)
    status: Mapped[str] = mapped_column(String(32))
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class LogEvent(Base):
    __tablename__ = "log_events"
    server: Mapped[str] = mapped_column(String(32), default="default", server_default="default", index=True)
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    host: Mapped[str] = mapped_column(String(256), index=True)
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    level: Mapped[str] = mapped_column(String(16))
    source: Mapped[str] = mapped_column(String(256))
    message: Mapped[str] = mapped_column(Text)
    item_path: Mapped[str] = mapped_column(String(850), default="", index=True)  # отчёт, упомянутый в записи
    cause: Mapped[str] = mapped_column(String(32), default="", index=True)  # ключ правила diagnose
    digest: Mapped[str] = mapped_column(String(40), default="", index=True)  # защита от повторной отправки


class Alert(Base):
    __tablename__ = "alerts"
    server: Mapped[str] = mapped_column(String(32), default="default", server_default="default")
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    key: Mapped[str] = mapped_column(String(300), index=True)  # для подавления повторов
    kind: Mapped[str] = mapped_column(String(64))
    severity: Mapped[str] = mapped_column(String(16))  # info | warning | critical
    item_path: Mapped[str] = mapped_column(String(850), default="")  # пусто = серверное оповещение
    message: Mapped[str] = mapped_column(Text)
    first_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)
    last_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    notified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    resolved: Mapped[bool] = mapped_column(Boolean, default=False, index=True)


class CollectorState(Base):
    __tablename__ = "collector_state"
    name: Mapped[str] = mapped_column(String(64), primary_key=True)
    cursor: Mapped[str] = mapped_column(String(128), default="")
    last_run: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    ok: Mapped[bool] = mapped_column(Boolean, default=True)
    error: Mapped[str] = mapped_column(Text, default="")


class LlmUsage(Base):
    __tablename__ = "llm_usage"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)
    user: Mapped[str] = mapped_column(String(256), index=True)
    model: Mapped[str] = mapped_column(String(128))
    prompt_tokens: Mapped[int] = mapped_column(Integer, default=0)
    completion_tokens: Mapped[int] = mapped_column(Integer, default=0)
    duration_ms: Mapped[int] = mapped_column(Integer, default=0)
    status: Mapped[int] = mapped_column(Integer, default=0)
