"""Настройки сервиса.

Базовые значения — из переменных окружения (.env). Всё, что относится ко входу, AD, PBIRS, оповещениям и LLM,
администратор меняет в веб-интерфейсе: эти значения лежат в БД (секреты зашифрованы) и накладываются поверх
.env без перезапуска. Список редактируемых ключей — app/settings_store.py.
"""
from __future__ import annotations

from functools import lru_cache
from typing import Literal

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    # --- общее (только .env) ---
    env: Literal["prod", "test", "dev"] = "prod"  # prod: отказ старта при опасных настройках
    hub_secret_key: str = ""  # ключ шифрования секретов в БД (install.sh генерирует)
    bootstrap_admin_login: str = "admin"
    bootstrap_admin_name: str = "Локальный администратор"
    demo_mode: bool = False  # демо: тестовые данные и учётка demo, без подключения к PBIRS
    bootstrap_admin_password: str = ""  # только для автоматизации; обычно пароль выдаёт install.sh (bootstrap-admin)
    policy_locked: list[str] = []  # ключи, которые нельзя менять из админки
    four_eyes: bool = False  # ослабления защиты подтверждает второй администратор
    public_url: str = "https://pbirs-hub.corp.local"
    database_url: str = "postgresql+psycopg://hub:hub@db:5432/hub"
    redis_url: str = "redis://redis:6379/0"
    cookie_name: str = "hub_sid"
    cookie_secure: bool = True
    session_absolute_hours: int = 8
    session_idle_minutes: int = 60
    max_sessions_per_user: int = 10
    login_max_failures: int = 5
    login_lock_seconds: int = 900
    retention_days: int = 180
    # информационные строки журналов PBIRS (ход обновлений) нужны для разбора недавних сбоев — храним меньше
    log_info_retention_days: int = 30

    # --- Keycloak (OIDC) ---
    oidc_enabled: bool = False  # включается в админке после настройки
    oidc_issuer: str = "https://keycloak.corp.local/realms/corp"
    oidc_internal_issuer: str = ""  # если сервер ходит в Keycloak по внутреннему адресу
    oidc_client_id: str = "pbirs-hub"
    oidc_client_secret: str = ""
    oidc_audience: str = ""  # пусто = client id
    oidc_scopes: str = "openid profile email"
    oidc_groups_claim: str = "groups"
    oidc_button_label: str = "Войти через корпоративный SSO"
    oidc_auto_redirect: bool = True
    group_source: Literal["ldap", "token", "merge"] = "ldap"
    oidc_ca_file: str = ""
    mfa_acr_values: list[str] = ["mfa", "2"]
    mfa_amr_values: list[str] = ["otp", "mfa", "hwk", "webauthn"]

    # --- AD / LDAP ---
    ldap_enabled: bool = False
    ldap_servers: list[str] = ["ldaps://dc1.corp.local:636"]
    ldap_start_tls: bool = False  # для ldap://… — обязательно
    ldap_timeout: int = 10
    ldap_ca_file: str = ""
    ldap_bind_dn: str = ""
    ldap_bind_password: str = ""
    ldap_base_dn: str = "DC=corp,DC=local"
    ldap_users_base_dn: str = ""  # пусто = ldap_base_dn
    ldap_groups_base_dn: str = ""
    ldap_user_filter: str = "(&(objectCategory=person)(objectClass=user))"
    ldap_group_filter: str = ""  # пусто = группы с префиксом
    ldap_nested_strategy: Literal["in_chain", "recursive"] = "in_chain"
    ldap_login_label: str = "Пароль домена"
    ldap_sync_all_users: bool = False
    ldap_domain: str = "CORP"  # NetBIOS-имя домена, как в PBIRS: CORP\\user
    ldap_group_prefix: str = "PBIRS-"
    ldap_match_claim: str = "preferred_username"
    ldap_match_attribute: Literal["sAMAccountName", "userPrincipalName", "mail", "objectGUID"] = "sAMAccountName"
    ldap_require_match: bool = True
    ldap_sync_minutes: int = 15
    password_login_enabled: bool = True

    # --- локальные учётные записи ---
    local_auth_enabled: bool = True  # единственный путь до настройки SSO
    local_min_length: int = 12

    # --- сертификаты УЦ (PEM) для всех исходящих TLS: Keycloak, LDAPS, PBIRS, LLM, SMTP, фото ---
    corp_ca_pem: str = ""

    # --- фото сотрудников ---
    photos_enabled: bool = True
    photo_oidc_claim: str = "picture"
    photo_ldap_attributes: list[str] = ["thumbnailPhoto", "jpegPhoto"]
    photo_allowed_hosts: list[str] = []  # пусто = только сервер Keycloak
    photo_sync_hours: int = 24
    photo_max_kb: int = 1024

    # --- роли ---
    admin_group: str = "PBIRS-Hub-Admins"
    admin_ad_group_enabled: bool = True  # false = только именные администраторы
    auditor_group: str = "PBIRS-Hub-Auditors"
    admin_require_mfa: bool = False

    # --- PBIRS ---
    pbirs_enabled: bool = False  # сборщики включаются, когда подключение настроено
    pbirs_server_name: str = "PBIRS"  # как основной сервер называется в интерфейсе, если серверов несколько
    pbirs_url: str = "https://pbirs.corp.local"  # без /reports
    pbirs_auth: Literal["kerberos", "ntlm", "none"] = "kerberos"
    pbirs_username: str = ""  # для ntlm: CORP\\svc-pbirs-hub
    pbirs_password: str = ""
    pbirs_ca_file: str = ""
    pbirs_sql_dsn: str = (
        "DRIVER={ODBC Driver 18 for SQL Server};SERVER=pbirs-sql.corp.local;DATABASE=ReportServer;"
        "UID=pbirs_hub_ro;PWD=;Encrypt=yes;TrustServerCertificate=no"
    )
    pbirs_ignore_principals: list[str] = [
        "BUILTIN\\Administrators",
        "BUILTIN\\Users",
        "NT AUTHORITY\\Authenticated Users",
        "Everyone",
    ]
    pbirs_ignore_group_names: list[str] = ["Domain Users"]

    # --- сборщики (секунды) ---
    probe_interval: int = 60
    executions_interval: int = 60
    refresh_interval: int = 300
    catalog_interval: int = 900

    # --- оповещения ---
    alert_repeat_minutes: int = 30
    alert_slow_report_p95_seconds: float = 30.0
    alert_cpu_percent: float = 90.0
    alert_agent_silence_minutes: int = 5
    smtp_host: str = ""
    smtp_port: int = 587
    smtp_user: str = ""
    smtp_password: str = ""
    smtp_from: str = "pbirs-hub@corp.local"
    alert_emails: list[str] = []
    alert_webhook_url: str = ""

    alert_language: Literal["ru", "en"] = "ru"  # язык писем и вебхуков с оповещениями

    # --- LLM-шлюз (OpenAI-совместимый) ---
    llm_enabled: bool = False
    llm_base_url: str = "http://llm.corp.local:8000/v1"
    llm_api_key: str = ""
    llm_models: list[str] = []  # пусто = любые
    llm_default_model: str = ""
    llm_timeout_seconds: int = 300
    # Запасная LLM для анализа отчётов, если внутренняя не настроена или не ответила.
    llm_fallback_enabled: bool = False
    llm_fallback_provider: Literal["anthropic", "openai"] = "anthropic"
    llm_fallback_base_url: str = ""  # пусто — адрес провайдера по умолчанию
    llm_fallback_api_key: str = ""
    llm_fallback_model: str = ""  # пусто — claude-opus-5-5 для anthropic
    llm_fallback_mask: bool = True  # заменять логины, серверы и адреса перед отправкой


@lru_cache
def base_settings() -> Settings:
    """Только .env, без значений из БД."""
    return Settings()


def get_settings() -> Settings:
    """.env + значения из админки (кэш по версии настроек в Redis)."""
    from .settings_store import effective

    return effective(base_settings())


get_settings.cache_clear = base_settings.cache_clear  # type: ignore[attr-defined]  # совместимость с тестами
