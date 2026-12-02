"""«Что настроить в Keycloak»: задание для администраторов Keycloak и JSON клиента для Clients → Import client."""
from __future__ import annotations

from typing import Any


def _origin(origin: str, s) -> str:
    return (origin or s.public_url).rstrip("/")


def items(s, origin: str = "") -> list[dict]:
    o = _origin(origin, s)
    aud = s.oidc_audience or s.oidc_client_id
    return [
        {"name": "Client ID", "value": s.oidc_client_id},
        {"name": "Client authentication", "value": "On (confidential)"},
        {"name": "Authentication flow", "value": "только Standard flow (без Implicit, Direct access grants, Service accounts)"},
        {"name": "Root URL / Home URL", "value": o, "copy": True},
        {"name": "Valid redirect URIs", "value": f"{o}/auth/callback", "copy": True},
        {"name": "Valid post logout redirect URIs", "value": f"{o}/auth/signout-callback##{o}/login", "copy": True},
        {"name": "Web origins", "value": o, "copy": True},
        {"name": "Front channel logout", "value": "On"},
        {"name": "Advanced → PKCE method", "value": "S256"},
        {"name": "Маппер Audience", "value": f"Included Client Audience = {aud}, Add to access token On"
            if aud == s.oidc_client_id else f"Included Custom Audience = {aud}, Add to access token On"},
        {"name": "Маппер Group Membership", "value": f"Token claim name = {s.oidc_groups_claim}, Full group path Off"},
        {"name": "Логин", "value": f"claim {s.ldap_match_claim} = {s.ldap_match_attribute} из AD "
                                   "(LDAP-федерация: username = sAMAccountName)"},
        {"name": "Фото", "value": f"атрибут {s.photo_oidc_claim} в User profile (ссылка до 255 символов) + маппер "
                                  f"User Attribute → claim {s.photo_oidc_claim}"},
        {"name": "MFA", "value": "ACR to LoA mapping: " + ", ".join(s.mfa_acr_values or ["mfa"])},
    ]


def client_json(s, origin: str = "") -> dict[str, Any]:
    o = _origin(origin, s)
    aud = s.oidc_audience or s.oidc_client_id

    def mapper(name: str, kind: str, config: dict) -> dict:
        return {"name": name, "protocol": "openid-connect", "protocolMapper": kind, "consentRequired": False,
                "config": {"id.token.claim": "true", "access.token.claim": "true", "userinfo.token.claim": "true",
                           **config}}

    audience_cfg = ({"included.client.audience": aud} if aud == s.oidc_client_id else {"included.custom.audience": aud})
    audience_cfg.update({"id.token.claim": "false", "access.token.claim": "true", "userinfo.token.claim": "false"})
    mappers = [
        {"name": "audience", "protocol": "openid-connect", "protocolMapper": "oidc-audience-mapper",
         "consentRequired": False, "config": audience_cfg},
        mapper("groups", "oidc-group-membership-mapper", {"claim.name": s.oidc_groups_claim, "full.path": "false"}),
        mapper("picture", "oidc-usermodel-attribute-mapper",
               {"user.attribute": s.photo_oidc_claim, "claim.name": s.photo_oidc_claim, "jsonType.label": "String"}),
    ]
    if s.ldap_match_claim not in ("preferred_username", "email", "sub"):
        mappers.append(mapper(s.ldap_match_claim, "oidc-usermodel-attribute-mapper",
                              {"user.attribute": s.ldap_match_claim, "claim.name": s.ldap_match_claim,
                               "jsonType.label": "String"}))
    acr_map = {v: i + 1 for i, v in enumerate(s.mfa_acr_values or [])}
    return {
        "clientId": s.oidc_client_id,
        "name": "PBIRS Hub",
        "description": "Мониторинг Power BI Report Server",
        "enabled": True,
        "protocol": "openid-connect",
        "publicClient": False,
        "clientAuthenticatorType": "client-secret",
        "standardFlowEnabled": True,
        "implicitFlowEnabled": False,
        "directAccessGrantsEnabled": False,
        "serviceAccountsEnabled": False,
        "frontchannelLogout": True,
        "rootUrl": o,
        "baseUrl": o + "/",
        "redirectUris": [f"{o}/auth/callback"],
        "webOrigins": [o],
        "attributes": {
            "pkce.code.challenge.method": "S256",
            "post.logout.redirect.uris": f"{o}/auth/signout-callback##{o}/login",
            "frontchannel.logout.session.required": "true",
            **({"acr.loa.map": __import__("json").dumps(acr_map)} if acr_map else {}),
        },
        "protocolMappers": mappers,
    }


def instruction_text(s, origin: str = "") -> str:
    lines = [f"Клиент Keycloak для PBIRS Hub ({_origin(origin, s)}), realm {s.oidc_issuer}", ""]
    lines += [f"• {i['name']}: {i['value']}" for i in items(s, origin)]
    lines += ["", "Проще всего: Clients → Import client → файл keycloak-client.json из админки хаба.",
              "После создания пришлите команде хаба секрет клиента (Credentials → Client secret).",
              "Если сертификат Keycloak выпущен внутренним УЦ — пришлите и корневой сертификат УЦ (PEM)."]
    return "\n".join(lines)
