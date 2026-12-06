# PBIRS Hub

**English** · [Русский](README.ru.md)

[![CI](https://github.com/LegionTauk/PBIRS-Hub/actions/workflows/ci.yml/badge.svg)](https://github.com/LegionTauk/PBIRS-Hub/actions/workflows/ci.yml) [![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)

Monitoring and analytics for **Power BI Report Server** (on-premises). PBIRS Hub shows who opens which reports,
how long they take to render and why they fail, which data refreshes and subscriptions are broken, and how the
server itself is doing. Then it tells you what to fix, in plain language.

Analysts sign in with their corporate account and see only the reports they have access to in PBIRS. Admins
see everything, including server logs and metrics.

![A failed report: from the overview to the cause in the PBIRS logs](docs/screenshots/demo.gif)

*From the overview to a failing report and the cause found in the PBIRS logs, in 20 seconds. Try it yourself with the [demo](#try-it-without-pbirs).*

## Features

* **Overview**: availability, failed refreshes and subscriptions, slowest and most failing reports, open alerts.
* **Reports**: every report with views, users, p50/p95 render time, error rate and a short list of problems.
* **Report page**:
  * **Analysis and recommendations**: errors and their likely cause, slow phases (data, processing, rendering),
    slowdowns compared with the previous period, broken refreshes, reports nobody opens.
  * **Visits and errors**: who opened the report and when, errors by type with explanations, Excel export.
  * **PBIRS logs**: server log lines for this report, grouped, with the root cause and what to do.
  * **AI explanation**, with a fallback chain: your internal LLM (any OpenAI-compatible API), then an external
    LLM (Anthropic or OpenAI-compatible) with logins, hosts, emails and IPs masked, then a rule-based analysis
    if no LLM is available.
* **Server**: CPU, memory, disks, Windows services and probe latency, collected by a small Windows agent that
  only makes outbound HTTPS calls.
* **Several PBIRS servers in one hub**: a Servers page with a health card per server, a server picker that
  narrows every page, and per-server permissions. See [docs/MULTI_SERVER.md](docs/MULTI_SERVER.md).
* **Alerts** by email and webhook when a refresh fails, a report slows down, the server is under pressure or
  PBIRS stops answering.
* **Sign-in**: Keycloak (OIDC), Active Directory password (LDAPS) or local accounts. Roles come from AD groups.
  Report visibility follows PBIRS permissions, enforced on the server.
* **Admin UI** for every setting, with "check before save", an audit log (hash chain), four-eyes approval for
  risky changes, and storage usage with manual cleanup.
* **pbix toolkit**: a local MCP server and chat that lets an LLM read the model open in Power BI Desktop
  (Report Server edition), run DAX and suggest performance fixes.
* **English and Russian** UI, analysis texts, Excel exports and alert messages.

| Overview | Reports |
|---|---|
| ![Overview](docs/screenshots/overview.png) | ![Reports](docs/screenshots/reports.png) |
| **Report analysis** | **PBIRS logs for a report** |
| ![Report analysis](docs/screenshots/report-analysis.png) | ![PBIRS logs](docs/screenshots/report-logs.png) |
| **Server** | |
| ![Server](docs/screenshots/server.png) | |

## Try it without PBIRS

The demo starts the hub with 30 days of realistic sample data. It does not connect to PBIRS, SQL Server,
Active Directory or any LLM.

```bash
git clone https://github.com/LegionTauk/PBIRS-Hub.git pbirs-hub && cd pbirs-hub
docker compose -f docker-compose.demo.yml up -d --build
```

Open http://localhost:8080 and sign in as `demo` / `Demo-Password-2026`. The demo uses fixed keys and
passwords, so keep it on localhost.

Stop and remove it with `docker compose -f docker-compose.demo.yml down -v`.

## How it works

```
Browser ──► web (React, nginx) ──► api (FastAPI) ──► PostgreSQL 16, Redis 7
                                     ▲   │
                                     │   ├── PBIRS REST API v2.0 (Kerberos or NTLM): catalog, refresh plans, subscriptions
                                     │   ├── ReportServer database (read only): ExecutionLog3, permissions
                                     │   ├── Active Directory (LDAPS), Keycloak (OIDC)
                                     │   └── LLM: internal → external (masked) → rules
                                     │
                   Windows agent on the PBIRS server (.NET 10): metrics, services, PBIRS log errors (push, HTTPS)
```

A `worker` container runs the collectors on a schedule. Details are in [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

## Install

Requirements: Linux x86-64, Docker 24+ with Compose v2, 2 vCPU, 4 GB RAM, 20 GB disk.

```bash
cp .env.example .env            # set POSTGRES_PASSWORD and HUB_SECRET_KEY (32+ characters)
docker compose up -d --build
docker compose exec api python -m app.manage bootstrap-admin    # prints the first admin password once
```

Or build the offline-friendly deployment package, which has its own `install.sh` that generates the keys and
prints the first admin password:

```bash
bash build-package.sh           # dist/pbirs-hub-deploy-<version>.tar.gz
```

Then sign in at `http://<server>:8080/login?local=1` and configure everything in **Settings**: Keycloak, Active
Directory, roles, CA certificates, PBIRS, alerts and LLM. Each section has a **Check** button that works on
unsaved values.

Put the hub behind a TLS reverse proxy (an example is in `deploy/Caddyfile`). For plain `http://` set
`COOKIE_SECURE=false`.

### What you need from your admins

| System | What |
|---|---|
| PBIRS | A service account with *System User* and *Browser* on the root; a keytab for Kerberos, or NTLM |
| SQL Server | A read-only login on the `ReportServer` database. See [docs/SQL_SERVER.en.md](docs/SQL_SERVER.en.md); the hub also generates the script |
| Active Directory | A read-only service account; groups for hub admins and auditors |
| Keycloak (optional) | A confidential client with PKCE and an *Audience* mapper. See [docs/AUTH.md](docs/AUTH.md) |
| PBIRS server (optional) | The Windows agent: `msiexec /i pbirs-hub-agent-<version>.msi /qn HUBURL=https://<hub> TOKEN=<token>` |
| LLM (optional) | An OpenAI-compatible endpoint, and/or an Anthropic or OpenAI key for the fallback |

## Documentation

| Document | Contents |
|---|---|
| [docs/SQL_SERVER.en.md](docs/SQL_SERVER.en.md) | SQL Server setup: read-only login, grants, network, connection string, common errors |
| [docs/MULTI_SERVER.md](docs/MULTI_SERVER.md) | Monitoring several PBIRS servers: adding servers, agents, permissions, upgrade notes |
| [packaging/README.md](packaging/README.md) | Deployment package, maintenance commands, backups, storage cleanup |
| [docs/AUTH.md](docs/AUTH.md) | Sign-in, roles, what to configure in Keycloak and AD, emergency access |
| [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) | Architecture, data sources, permission model, security |
| [agent-windows/README.md](agent-windows/README.md) | Windows agent |
| [pbix-toolkit/README.md](pbix-toolkit/README.md) | LLM toolkit for Power BI Desktop |

Every document also has a Russian version next to it (`*.ru.md`).

## Development

```bash
cd backend
python3.12 -m venv .venv && . .venv/bin/activate && pip install -r requirements-dev.txt
pytest                                   # external systems are mocked; SQLite by default
TEST_POSTGRES_URL=postgresql+psycopg://... pytest   # also run against Postgres

# API with demo data on SQLite (needs Redis)
DATABASE_URL=sqlite:///hub.db REDIS_URL=redis://localhost:6379/0 ENV=dev DEMO_MODE=true \
  HUB_SECRET_KEY=dev-key-at-least-32-characters-long COOKIE_SECURE=false PUBLIC_URL=http://localhost:5173 \
  uvicorn app.main:app --reload

cd frontend && npm install && npm run dev   # http://localhost:5173, proxies the API to :8000
```

See [CONTRIBUTING.md](CONTRIBUTING.md) before opening a pull request.

## Security

Please report vulnerabilities privately, as described in [SECURITY.md](SECURITY.md).

## License

[MIT](LICENSE). Power BI and Power BI Report Server are trademarks of Microsoft. This project is not affiliated
with Microsoft.
