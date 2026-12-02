from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class Principal:
    sub: str  # objectGUID из AD (если связан), иначе sub из токена
    username: str  # sAMAccountName
    display_name: str = ""
    email: str = ""
    groups: list[str] = field(default_factory=list)  # ВСЕ группы AD из зеркала (транзитивно)
    auth_method: str = ""  # oidc | ldap | local | token
    ad_linked: bool = False
    mfa: bool = False
    via_token: bool = False
    session_sub: str = ""  # sub в реестре сессий (для локальных — local:<логин>)
    local: bool = False  # локальная учётка хаба (всегда администратор, без MFA-требования)
    must_change_password: bool = False
    # вычисляется при загрузке
    in_admin_group: bool = False
    in_auditor_group: bool = False
    named_admin: bool = False  # именной администратор (local:admins)
    admin_require_mfa: bool = False
    grant_scopes: list[list[str]] = field(default_factory=list)  # области выдач; [] в списке = без ограничения
    toolkit: bool = False

    @property
    def photo_sub(self) -> str:
        return self.sub

    @property
    def principals(self) -> set[str]:
        return {f"user:{self.sub}"} | {f"group:{g.lower()}" for g in self.groups}

    @property
    def is_admin(self) -> bool:
        if self.via_token:  # по токену API права администратора не даются никогда
            return False
        if self.local:
            return True
        return self.in_admin_group and (self.mfa or not self.admin_require_mfa)

    @property
    def is_auditor(self) -> bool:
        return not self.via_token and (self.in_auditor_group or self.is_admin)

    @property
    def sees_everything(self) -> bool:
        return self.is_admin or self.is_auditor

    @property
    def is_analyst(self) -> bool:
        return bool(self.grant_scopes)

    @property
    def has_access(self) -> bool:
        return self.sees_everything or self.is_analyst

    @property
    def can_use_toolkit(self) -> bool:
        return self.is_admin or self.toolkit

    def to_public(self) -> dict:
        return {
            "sub": self.sub,
            "username": self.username,
            "display_name": self.display_name or self.username,
            "email": self.email,
            "auth_method": self.auth_method,
            "mfa": self.mfa,
            "local": self.local,
            "must_change_password": self.must_change_password,
            "roles": {
                "admin": self.is_admin,
                "auditor": self.is_auditor,
                "analyst": self.is_analyst,
                "toolkit": self.can_use_toolkit,
            },
            "admin_needs_mfa": self.in_admin_group and not self.is_admin and not self.via_token,
            "scopes": self.grant_scopes,
        }
