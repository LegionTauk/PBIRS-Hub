# Развёртывание

[English](README.md) · **Русский**

1. `cp .env.example .env`, задайте `POSTGRES_PASSWORD` и `HUB_SECRET_KEY` (≥ 32 символов) (остальное — в веб-интерфейсе, раздел «Настройки»).
2. Корпоративный CA (`*.crt`) — в `deploy/certs/`.
3. Kerberos к PBIRS (рекомендуется):
   * учётка `svc-pbirs-hub` в AD;
   * keytab: `ktpass /princ svc-pbirs-hub@CORP.LOCAL /mapuser CORP\svc-pbirs-hub /pass * /ptype KRB5_NT_PRINCIPAL /crypto AES256-SHA1 /out pbirs.keytab`;
   * положите `pbirs.keytab` в `deploy/secrets/`, поправьте `deploy/krb5.conf`;
   * у службы PBIRS должен быть SPN `HTTP/pbirs.corp.local`.
   Если Kerberos пока не готов: `PBIRS_AUTH=ntlm` и логин/пароль сервисной учётки в Настройках
   (тогда уберите из `docker-compose.yml` монтирование keytab).
4. `docker compose up -d --build`
5. Первый администратор: `docker compose exec api python -m app.manage bootstrap-admin` — печатает временный пароль
   один раз. Вход: `/login?local=1` (сменить пароль при входе). Подробно — `docs/AUTH.ru.md`.
   Дальше «Настройки»: AD, Keycloak, PBIRS, SQL, оповещения, LLM. Администраторы из AD — группа `PBIRS-Hub-Admins`.
6. Токен агента: в админке «Агенты» или `docker compose exec api python -m app.manage agent-token PBIRS01`.
7. TLS: корпоративный обратный прокси на `127.0.0.1:8080` или `deploy/Caddyfile`.

Резервный вход, если Keycloak сломан: `https://<хаб>/login` (или `/auth/login?local=1`).
