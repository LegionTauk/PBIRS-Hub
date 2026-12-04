# Deployment

**English** · [Русский](README.ru.md)

1. `cp .env.example .env` and set `POSTGRES_PASSWORD` and `HUB_SECRET_KEY` (at least 32 characters). Everything
   else is configured in the web UI, under Settings.
2. Put your corporate CA certificates (`*.crt`) into `deploy/certs/`.
3. Kerberos to PBIRS (recommended):
   * create the service account `svc-pbirs-hub` in AD;
   * create a keytab: `ktpass /princ svc-pbirs-hub@CORP.LOCAL /mapuser CORP\svc-pbirs-hub /pass * /ptype KRB5_NT_PRINCIPAL /crypto AES256-SHA1 /out pbirs.keytab`;
   * put `pbirs.keytab` into `deploy/secrets/` and edit `deploy/krb5.conf`;
   * the PBIRS service needs the SPN `HTTP/pbirs.corp.local`.

   If Kerberos is not ready yet, use `PBIRS_AUTH=ntlm` and the service account login and password in Settings
   (and remove the keytab mount from `docker-compose.yml`).
4. `docker compose up -d --build`
5. First administrator: `docker compose exec api python -m app.manage bootstrap-admin` prints a temporary password
   once. Sign in at `/login?local=1` and change the password. Details are in [docs/AUTH.md](../docs/AUTH.md).
   Then go to Settings: AD, Keycloak, PBIRS, SQL, alerts, LLM. AD administrators are the `PBIRS-Hub-Admins` group.
6. Agent token: in the admin UI under Agents, or `docker compose exec api python -m app.manage agent-token PBIRS01`.
7. TLS: a corporate reverse proxy in front of `127.0.0.1:8080`, or `deploy/Caddyfile`.

Fallback sign-in if Keycloak is broken: `https://<hub>/login?local=1`.
