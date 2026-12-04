# PBIRS Hub 0.9.0: deployment package (Docker)

**English** · [Русский](README.ru.md)

The package is small (about 300 KB) and contains no prebuilt images. `install.sh` builds `pbirs-hub-api` and
`pbirs-hub-web` on the server from `build/`: base images (Ubuntu 24.04, nginx), apt packages, ODBC Driver 18 and
pip packages are downloaded during the build. PostgreSQL 16 and Redis 7 are downloaded too. The frontend is
already built, so Node.js is not needed.

Prebuilt images are also published to GHCR with every release: `ghcr.io/legiontauk/pbirs-hub-api` and
`ghcr.io/legiontauk/pbirs-hub-web`.

| File | What it is |
|---|---|
| `install.sh` | Creates `.env` with passwords and keys, builds the images, starts the hub |
| `docker-compose.yml` | db, redis, api, worker, web |
| `.env.example` | The minimum to start (install.sh fills it in) |
| `AUTH.md` | Sign-in, catalog, admin UI, what to do in Keycloak and AD, emergency access |
| `SQL_SERVER.en.md` | SQL Server setup: read-only login, grants, network, common errors |
| `env.full.example` | Every parameter, if you prefer `.env` to the web UI |
| `build/api` | API sources and Dockerfile |
| `build/web` | The built web UI and nginx |
| `certs/` | Put your corporate CA (`*.crt`) here |
| `secrets/` | Put `pbirs.keytab` for Kerberos here |
| `krb5.conf` | Kerberos: set the realm and controllers |
| `Caddyfile.example` | A TLS proxy option if you don't have a corporate one |

## Requirements

* Linux x86-64, Docker 24+ with Compose v2, 2 vCPU, 4 GB RAM, 20 GB disk.
* Access from the server during installation: Docker Hub (or a mirror), archive.ubuntu.com,
  packages.microsoft.com, pypi.org. Directly or through a proxy: `HTTPS_PROXY=… bash install.sh`. For a proxy that
  intercepts TLS, put its CA into `certs/` and set `APT_HTTPS=1`.
* At runtime: LDAPS to the domain controllers; HTTPS to Keycloak and PBIRS; 1433 (or the instance port) to the SQL
  Server with the ReportServer database; HTTPS to the LLM.

## Install

```bash
tar xzf pbirs-hub-deploy-0.9.0.tar.gz && cd pbirs-hub-deploy
cp /path/corp-ca.crt certs/      # if LDAPS/Keycloak/PBIRS use internal certificates
bash install.sh                  # 3–5 minutes; prints the admin login and temporary password at the end
```

`install.sh` creates `.env` by itself: it generates `POSTGRES_PASSWORD` and `HUB_SECRET_KEY` (the key that encrypts
stored secrets; keep `.env` somewhere safe). At the end it prints the login and temporary password of the first
administrator **once**; the password is not stored anywhere. Nothing needs to be filled in before installation.

If you open the hub at `http://server:8080` without a TLS proxy, set `COOKIE_SECURE=false` and `HUB_BIND=0.0.0.0`
in `.env`, then run `docker compose up -d`.

## First sign-in and setup

1. Open `http://<server>:8080/login?local=1`, sign in with the printed login and password, and set your own
   password.
2. **Settings → Sign-in and catalog**: Overview, Keycloak, Active Directory, Groups and roles, CA certificates,
   Local accounts, Employee photos, User check, Change log. **Hub connections**: General, PBIRS, Alerts, LLM.
   * Each section has **Check**, which works with unsaved values and saves nothing.
   * A bar at the bottom shows what changed, the reason, **Cancel** and **Check and save**. If saving could lock
     someone out (a check failed, you are turning off your own sign-in method…), the hub warns you and asks you to
     **Save anyway**.
   * The Keycloak section has **What to configure in Keycloak**: instructions and a client JSON to import.
3. Details, including instructions for the Keycloak and AD admins and an error reference, are in `AUTH.md`.

### What to prepare in advance

1. **Keycloak**: a confidential client `pbirs-hub`, redirect `https://<hub>/auth/callback`, PKCE S256, an
   *Audience* mapper for this client (otherwise `aud=account` and sign-in fails).
2. **AD**: a read-only service account, groups `PBIRS-Hub-Admins` and `PBIRS-Hub-Auditors`.
3. **SQL Server**: a read-only login on the `ReportServer` database; the connection string goes into Settings. The
   grant script and step-by-step guide are in `SQL_SERVER.en.md` and in Settings → PBIRS → What to configure on SQL
   Server.
4. **PBIRS**: give `svc-pbirs-hub` the *System User* and *Browser* roles on the root.
   * Kerberos (recommended): create a keytab with
     `ktpass /princ svc-pbirs-hub@CORP.LOCAL /mapuser CORP\svc-pbirs-hub /pass * /ptype KRB5_NT_PRINCIPAL /crypto AES256-SHA1 /out pbirs.keytab`,
     put it into `secrets/pbirs.keytab`, and edit `krb5.conf`.
   * Or simpler: NTLM with the service account login and password in Settings.

## TLS

The web UI listens on `127.0.0.1:8080` without TLS. Publish it through a corporate reverse proxy with the hub
certificate (header `X-Forwarded-Proto: https`) or through `Caddyfile.example`. Set the external `https://…`
address in Settings → General.

## Maintenance

```bash
docker compose ps                         # status
docker compose logs -f api worker         # logs
docker compose exec api python -m app.manage set-password admin    # temporary password (forgot password)
docker compose exec api python -m app.manage identity-reset        # broken sign-in settings → back to .env values
docker compose exec api python -m app.manage audit-verify          # verify the audit log chain
docker compose exec api python -m app.manage add-admin <AD login>
docker compose exec api python -m app.manage agent-token <server>
docker compose exec api python -m app.manage sync-ad
docker compose exec db pg_dump -U hub hub | gzip > backup-$(date +%F).sql.gz   # backup
```

Upgrade: unpack the new package next to the old one, move `.env`, `certs/` and `secrets/` over, and run
`bash install.sh`. Data lives in the `pbirs-hub_pgdata` volume and is kept.

If Keycloak is down, sign in with a domain password or a local account: `https://<hub>/login?local=1`.

### Interface language

The hub speaks English and Russian. The language comes from the browser; the RU / EN switch is at the bottom of
the left panel and on the sign-in page (the choice is remembered in the browser). Analysis texts,
recommendations, Excel exports and AI answers follow the selected language. The language of alert emails and
webhooks is set in Settings → Alerts. Report paths, logins and PBIRS log lines are not translated.

### Disk space and emergency cleanup

Settings → General → **Space used by the hub** shows the size of the database and of each history table (agent
logs, report executions, metrics, probes, refreshes, closed alerts, LLM usage, syncs), their row counts and oldest
date, Redis memory, and free disk space on the server.

History older than "Keep history, days" is deleted automatically once a day. To free space urgently, an
administrator selects the data, chooses "older than N days" (or "all") and gives a reason; the cleanup is
recorded in the audit log. The audit log and open alerts are never deleted.

After deletion Postgres reuses the freed space, but the database files do not shrink. To give space back to the
disk, choose "compact tables (VACUUM FULL)". The tables are locked meanwhile (minutes for large logs), and you need
free space roughly the size of the table being compacted.

## Report page

Everything about a report is on its page (click a report in the Reports list), in tabs:

* **Analysis and recommendations**: what is wrong and what to do (errors and their cause, slowness, slowdowns,
  failing refreshes and subscriptions, reports nobody opens), render time findings and the PBIRS log summary. The
  **AI conclusion from logs and errors** button works as a chain: first the internal LLM from Settings → LLM; if it is not configured
  or does not answer, the fallback LLM (Anthropic or any OpenAI-compatible API, enabled separately in the same
  section); if there is none, a rule-based analysis without AI. Logins, server names, addresses and IPs are
  replaced with labels (`<user1>`, `<host1>`) before they reach the external model, and restored in the answer;
  this is controlled by "Hide logins, servers and addresses".
* **Visits and errors**: who opened the report and when, errors by type with explanations, filters (user, error
  type or code), Excel export.
* **PBIRS logs**: server log entries about this report with analysis: the main cause, what to do, repeating
  errors without a known pattern; filters and search. The entries come from the hub agent. Entries that name the
  report are visible to everyone with access to the report; server errors in the same minute that don't name it
  are visible only to administrators and auditors.
* **Refreshes and subscriptions**: data refresh history with the cause of each failure.

**Export to Excel** in the report header gives one file: analysis and recommendations, views, an error summary and
log entries. In the Reports list the Problems column shows the main finding for each report.

## Agent on the PBIRS server (logs, metrics)

Each GitHub release has `pbirs-hub-agent-<version>.msi`. On the PBIRS server run it and enter the hub address and
the token (Administration → Agents), or install silently as an administrator:
`msiexec /i pbirs-hub-agent-<version>.msi /qn HUBURL=https://<hub> TOKEN=<token>`. Uninstall it in Settings → Apps.
The agent only sends data to the hub (outbound HTTPS); no inbound ports are needed. See
[agent-windows/README.md](../agent-windows/README.md).

## Reports page

The report list comes from the PBIRS catalog (the ReportServer database, or the PBIRS REST API if the database is
not reachable; the source and the update time are shown at the bottom of the page). Execution times, errors and
views come only from `ExecutionLog3` in the ReportServer database: until SQL access works, those columns are empty.
An employee sees only reports they have PBIRS permissions for and a hub grant. Filters: period (including custom
dates), folder, type, with errors only, slow, opened / not opened.

## If the Overview shows zeros or collector errors

* **catalog / executions: `Login timeout expired (HYT00)`**: the hub cannot reach the SQL Server with the
  ReportServer database. Click **Check SQL** in Settings → PBIRS: it checks DNS, the TCP port and the login step by
  step. Common causes: a firewall between the hub and SQL Server (TCP 1433 or the instance port); a named instance
  without a port (use `SERVER=host,port`, UDP 1434 is usually blocked); the SQL Server name does not resolve in the
  container. Check from the hub server:
  `docker compose exec api python -c "import socket; socket.create_connection(('sql-host', 1433), 5); print('ok')"`.
  Until the catalog loads, employees see zeros, because report permissions come from the ReportServer database.
* **refreshes: `405 Method Not Allowed` on `CacheRefreshPlans`**: since 0.5.1 the hub falls back to collecting plans
  per Power BI report.
* **An employee sees an error with a request number**: find it with `docker compose logs api | grep <number>`.
