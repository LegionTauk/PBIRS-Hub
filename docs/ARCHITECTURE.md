# PBIRS Hub architecture

**English** · [Русский](ARCHITECTURE.ru.md)

PBIRS Hub is a service for administrators and analysts who work with Power BI Report Server (on-premises):

1. **PBIRS monitoring**: availability, scheduled data refreshes, subscriptions, render errors and times, who
   opens what, server load.
2. **Access to monitoring** is granted by an administrator, and an analyst only sees the reports they have
   permissions for in PBIRS.
3. **A toolkit for the open .pbix** in Power BI Desktop (Report Server edition): a local tool and MCP server
   that let an LLM (any OpenAI-compatible API) read the model, run DAX, find performance problems and
   suggest fixes.
4. **Sign-in** with a hybrid scheme (see [AUTH.md](AUTH.md)): Keycloak confirms identity, Active Directory
   decides permissions, and an AD password sign-in works as a fallback.

Target environment: PBIRS 1.27 (September 2026), the ReportServer catalog database on SQL Server 2019,
corporate Keycloak and Active Directory, a Linux server with Docker for the hub, and the Windows Server that
runs PBIRS.

---

## 1. Components

```
                    ┌──────────────── Active Directory ────────────────┐
                    │ users, (nested) groups, objectGUID               │
                    └───────▲──────────────────────────────▲───────────┘
                            │ LDAPS: sync, password sign-in │ Kerberos (service account keytab)
                            │                              │
 Browser ──cookie──► ┌──────┴──────────────────────────────┴─────────┐        ┌──────────── Windows Server ───────────┐
   │                 │ PBIRS Hub (Linux, Docker)                       │ REST   │ Power BI Report Server 1.27            │
   │                 │  • api: FastAPI (Python 3.12)                   ├───────►│  /reports/api/v2.0  (Negotiate)        │
   │  302 OIDC       │  • web: React + TypeScript (nginx)              │ SQL    │  ReportServer DB (SQL Server 2019)     │
   └──────────────►  │  • worker: scheduled collectors                 ├───────►│   ExecutionLog3, Catalog, Policies     │
      Keycloak ◄─────┤  • PostgreSQL 16: AD mirror, metrics, ACLs      │        │                                        │
                     │  • Redis 7: sessions, rate limits, cache        │◄───────┤ PBIRS Hub Agent (.NET 10, service)     │
                     │  • LLM gateway: /llm/v1 (OpenAI-compatible)     │ HTTPS  │  counters, services, PBIRS logs        │
                     └──────────────────────▲──────────────────────────┘ push   └────────────────────────────────────────┘
                                            │ HTTPS: personal token
                     ┌──────────────────────┴──────────────────────────┐
                     │ Analyst workstation (Windows)                    │
                     │  Power BI Desktop (RS) ── msmdsrv on localhost:N │
                     │  pbix-toolkit (.NET 10): CLI + MCP server        │
                     │   ↳ TOM / ADOMD.NET → the open model             │
                     │   ↳ LLM through the hub gateway or directly      │
                     └─────────────────────────────────────────────────┘
```

| Component | Where | What it does |
|---|---|---|
| `backend/` (api + worker) | Linux, Docker | Sign-in, permissions, REST API for the UI, PBIRS collectors, analysis, alerts, LLM gateway |
| `frontend/` | Linux, Docker (nginx) | UI: overview, reports, report pages, refreshes, subscriptions, server, admin, pbix toolkit page |
| `agent-windows/` | Windows Server with PBIRS | A Windows service: performance counters, service state, PBIRS log errors. Outbound HTTPS only |
| `pbix-toolkit/` | Analyst PC | Finds models open in Desktop and exposes them to an LLM as tools (MCP or built-in chat) |
| PostgreSQL, Redis | Linux, Docker | Storage and sessions |

Why an agent on Windows: PBIRS logs (`LogFiles\*.log`), Windows counters and service state cannot be read from
outside without WinRM and admin rights on the server. The agent pushes data itself, so no inbound ports need
to be opened on the PBIRS server, and the hub has no rights on the Windows server.

---

## 2. Monitoring data sources

| What | Source | How often |
|---|---|---|
| Web portal and service availability | HTTP probes of `/reports/api/v2.0/System`, `/reports/`, `/ReportServer` with timing | 1 min |
| Catalog (folders, reports, datasets) | `ReportServer` DB: `dbo.Catalog`; REST API as a fallback | 15 min |
| Folder and report permissions | `ReportServer` DB: `dbo.Catalog` + `dbo.PolicyUserRole` + `dbo.Users` + `dbo.Roles`; REST API as a fallback | 15 min |
| Who opens what, errors and render times | `ReportServer` DB: the `dbo.ExecutionLog3` view (incremental by `TimeStart`) | 1 min |
| Power BI report data refreshes | REST: `CacheRefreshPlans` and `CacheRefreshPlans({id})/History` | 5 min |
| Subscriptions (email, file share) | REST: `Subscriptions` (`LastStatus`, `LastRunTime`) | 5 min |
| Server load | Agent: CPU, memory, disks, processes `msmdsrv`, `RSHostingService`, `ReportingServicesService`, `RSPortal`, `RSPowerBI` | 30 s |
| Service state | Agent: the `PowerBIReportServer` service | 30 s |
| Log errors | Agent: tail of `…\PBIRS\LogFiles\*.log`, errors and warnings with stack traces | 30 s |

Notes:

* PBIRS keeps `ExecutionLog3` for `ExecutionLogDaysKept` days (60 by default). The hub copies the rows and keeps
  them for its own retention period (Settings → General → Keep history, days).
* For Power BI reports `ExecutionLog3` records internal actions (`ItemAction`): opening the model, visual
  queries and so on. The hub stores `ItemAction` as is and shows report opens separately from queries.
* SQL Server: the hub needs a **read-only** login on `ReportServer` with `SELECT` on the tables and the view
  above. See [SQL_SERVER.en.md](SQL_SERVER.en.md). The hub never writes to the PBIRS catalog.

---

## 3. How the hub reaches PBIRS

PBIRS supports only Windows authentication (Negotiate/NTLM) and does not accept Keycloak OIDC tokens. So the
hub calls PBIRS **as a service account** and checks user permissions itself (section 5).

| Channel | Account | Permissions |
|---|---|---|
| PBIRS REST API | `svc-pbirs-hub` (AD) | System role **System User** and **Browser** on the root. Reading is enough for subscriptions and refresh plans. Reading other users' subscriptions needs **Content Manager** on the root |
| ReportServer DB | SQL login `pbirs_hub_ro` or `svc-pbirs-hub` (Windows) | `SELECT` on the objects listed in section 2 |

From a Linux container, Windows authentication goes through **Kerberos with a keytab**. The PBIRS service
account needs an `HTTP/<PBIRS server name>` SPN. NTLM is the fallback: simpler to set up but weaker. For SQL
Server a read-only SQL login with TLS (`Encrypt=yes`) is the simplest option.

---

## 4. Sign-in and roles

Details for administrators are in [AUTH.md](AUTH.md): first sign-in, the "Sign-in and catalog" admin section,
CA certificates, photos, what to configure in Keycloak and AD.

* **Local sign-in first.** After installation only the local `admin` account works. `install.sh` prints its
  password once, and no session is issued until the password is changed. Local accounts are always
  administrators, use PBKDF2-SHA256 hashes and brute-force lockout, and stay available as emergency access
  (`/login?local=1`).
* **Settings in the admin UI.** Keycloak, AD, PBIRS, SQL, alerts and LLM are configured in Settings and stored
  in the database on top of `.env`. Secrets are encrypted with a Fernet key derived from `HUB_SECRET_KEY`, and
  the browser only gets a mask. Changes apply at once: a settings version in Redis invalidates the cache in
  every process. Each section can check the connection with unsaved values.
* Backend-for-frontend sign-in through Keycloak (Authorization Code + PKCE, confidential client). Tokens stay
  on the server in Redis; the browser gets an HttpOnly cookie.
* Fallback sign-in with a domain password (LDAPS, brute-force protection, CSRF) at `/login?local=1`.
* AD mirror in PostgreSQL: users, groups and **transitive** membership (`LDAP_MATCHING_RULE_IN_CHAIN`), synced
  every 15 minutes. `objectGUID` is the single identifier.
* `GROUP_SOURCE=ldap`: groups come from the mirror, Keycloak only confirms identity.

Besides groups with the application prefix (`PBIRS-*`), the mirror syncs **every AD group that appears in PBIRS
permissions** (from `PolicyUserRole`). Without that the hub could not tell which folders an analyst can reach
through a group such as `CORP\Finance-Analysts`.

| Role | How it is assigned | What it gives |
|---|---|---|
| Administrator | A local hub account, the AD group `PBIRS-Hub-Admins`, or a named account in `local:admins` | Everything: all monitoring, access grants, settings, LLM gateway. Requires MFA if `ADMIN_REQUIRE_MFA=true` |
| Auditor | The AD group `PBIRS-Hub-Auditors` | All monitoring and the audit log, read-only |
| Analyst | An **access grant** by an administrator, to a user or an AD group, optionally limited to folders | Monitoring of their own reports (section 5), pbix toolkit, personal tokens |
| Everyone else | Signed in without a grant | An "Access not granted" page |

---

## 5. How an analyst sees "their" reports

A catalog item (report, folder, dataset) is visible to an analyst when:

```
visible(item) =  has_PBIRS_permission(item, user)
             AND has_hub_grant(user)
             AND path(item) is inside the grant scope (if a scope is set)
```

* **PBIRS permission**: the item has any role in `PolicyUserRole` (Browser, Content Manager, Publisher and so on)
  for the user's `DOMAIN\login` or any of their AD groups, nested ones included. PBIRS inheritance is already
  resolved: `Catalog.PolicyID` holds the effective policy of each item.
* **Hub grant**: an administrator grants the Analyst role to a user or an AD group. A grant can list folders
  (`/Finance`, `/Sales/Reports`); visibility is then narrowed to them.
* Administrators and auditors see everything.
* The filter is applied on the server to every query: reports, executions, refreshes, subscriptions, alerts,
  report log lines. Server data (load, unattributed log lines, availability) is visible only to
  administrators and auditors.
* Built-in and broad principals (`BUILTIN\Administrators`, `NT AUTHORITY\*`, `Everyone`, `Domain Users`) **do not
  grant visibility** by default (`PBIRS_IGNORE_PRINCIPALS`), so a default PBIRS setting does not expose the whole
  server to every analyst.

Permissions are recalculated after each catalog and AD sync. Changes in AD and PBIRS arrive within 15 minutes;
hub grants apply at once.

---

## 6. Analysis

The hub turns raw data into findings with an explanation and a suggested fix:

* **Per report**: error rate and the main cause, new errors, errors for a single user, slow phases (data
  retrieval, processing, rendering), slowdown compared with the previous period, broken refreshes and
  subscriptions, reports nobody opens.
* **PBIRS logs**: log lines are attributed to reports by path, grouped by known patterns, and summarised into a
  root cause and what to do. Repeating errors without a known pattern are listed separately.
* **AI explanation**: a fallback chain.
  1. The internal LLM from Settings → LLM (any OpenAI-compatible API).
  2. If it is not configured or does not answer, the fallback LLM (Anthropic or OpenAI-compatible). Logins,
     host names, emails, URLs and IP addresses are replaced with labels (`<user1>`, `<host1>`) before sending
     and restored in the answer.
  3. If no LLM answers, a rule-based summary of the same facts.

Analysis texts follow the UI language (English or Russian).

---

## 7. Alerts

| Rule | Condition | Who |
|---|---|---|
| Server unavailable | 3 failed probes in a row | administrators |
| Service stopped | the agent reported `Stopped` | administrators |
| Agent silent | no data for more than 5 minutes | administrators |
| Refresh failed | a new history row with an error status | administrators, and analysts who can see the report in the hub |
| Subscription failed | `LastStatus` contains an error | same |
| Slow report | p95 of `TimeEnd − TimeStart` over an hour is above the threshold | same |
| Load | CPU > 90 % or free memory < 10 % for more than 5 minutes | administrators |

In the hub an analyst sees alerts only for their own reports; server alerts are visible to administrators and
auditors. Email and webhook alerts go to the addresses in Settings → Alerts.

Delivery: the Alerts page in the hub, email (SMTP) and a webhook (Teams, Mattermost, or a Telegram bot through a
relay). The same alert repeats at most once every 30 minutes. The email and webhook language is a separate
setting.

---

## 8. Toolkit for the open .pbix

### 8.1. How it works

When Power BI Desktop (Report Server edition) opens a file, it starts a local Analysis Services instance
(`msmdsrv.exe`) on a random port `localhost:N`. The port is written to `msmdsrv.port.txt` in the workspace folder
(`%LOCALAPPDATA%\Microsoft\Power BI Desktop SSRS\AnalysisServicesWorkspaces\AnalysisServicesWorkspace…\Data\`).
The toolkit connects to it the same way DAX Studio and Tabular Editor do: **TOM** for metadata and model
changes, **ADOMD.NET** for DAX queries and DMVs.

`pbix-toolkit` (.NET 10, Windows) has these modes:

| Mode | Command | Purpose |
|---|---|---|
| List models | `pbix-toolkit list` | Which files are open, port, database name |
| MCP server | `pbix-toolkit mcp` | Plugs into any MCP client (Claude Desktop, VS Code, Cursor and others) as a set of tools |
| Built-in chat | `pbix-toolkit chat` | A chat with an LLM through any OpenAI-compatible API, with the same tools |
| Check | `pbix-toolkit check` | Best-practice check of the model without an LLM |

Tools (the same for MCP and chat):

| Tool | What it does | Changes the model |
|---|---|---|
| `list_instances` | open files and ports | no |
| `get_model_overview` | tables, columns, measures (with DAX), relationships, roles, size | no |
| `run_dax` | run a DAX query, return up to N rows | no |
| `time_dax` | run a query several times with a cleared cache, return timings | no |
| `vertipaq_stats` | column and table sizes, cardinality (DMV `DISCOVER_STORAGE_TABLE_COLUMN_SEGMENTS`) | no |
| `validate_dax` | validate a measure expression without saving | no |
| `best_practice_check` | model checks: bidirectional and many-to-many relationships, auto date/time, Double type, calculated columns, `IFERROR`, `FILTER` over a table, division with `/`, summarizable keys, measures without a format | no |
| `report_layout` | pages and visuals from the .pbix: type, title, fields and measures used | no |
| `upsert_measure` | create or change a measure (with DAX validation) | **yes**, only with `--allow-write` |
| `delete_measure` | delete a measure | **yes**, only with `--allow-write` |

Model changes appear in the open Desktop, but **the user saves the file** (Ctrl+S). Before a change the tool
backs up the model definition (TMSL) to `%LOCALAPPDATA%\pbix-toolkit\backups`.

### 8.2. Visuals

Desktop has no supported API for editing visuals in an open file: the report layout is stored inside the .pbix
and is read only when the file opens. So the LLM:

* sees which measures and columns visuals use (`report_layout` reads a copy of the .pbix, both the classic
  layout and PBIR);
* suggests visual changes as text and builds DAX measures for them;
* changes only the model (measures), which shows up in every visual at once.

If your Desktop for Report Server supports the project format (`.pbip`, PBIR), visual editing can be added as a
separate step.

### 8.3. LLM

* Any **OpenAI-compatible** API (`/v1/chat/completions` with `tools`): an internal model (vLLM, Ollama,
  LM Studio, LiteLLM), a cloud provider, or a corporate gateway.
* **Recommended: through the hub LLM gateway** (`https://hub/llm/v1`). The provider key stays on the server,
  the analyst uses a personal hub token, every request is audited (who, model, tokens, time), and an
  administrator can turn access off or restrict models.
* A provider can also be set directly in `pbix-toolkit.json` if the gateway is not needed.
* Model metadata and query results are sent to the LLM. For sensitive data `run_dax` limits the number of rows
  (`MaxRows`, 50 by default), and `--metadata-only` disables tools that return data.

---

## 9. Security

* Keycloak tokens and secrets never reach the browser; cookies are `HttpOnly; Secure; SameSite=Lax`.
* All connections use TLS: LDAPS, HTTPS to PBIRS and Keycloak, `Encrypt=yes` to SQL Server.
* Service accounts are read-only (AD, PBIRS, ReportServer).
* Agent: a separate token per server (only the hash is stored), outbound requests only, mTLS possible through
  the reverse proxy.
* Analyst personal tokens: hash only, expiry, revocation, usage audit; a token never grants admin rights.
* The visibility filter runs on the server, not in the UI.
* `pbix-toolkit` talks only to `localhost`; model changes need an explicit flag and make a backup.
* Audit log with a hash chain: sign-ins, access grants and revocations, token creation, settings changes, data
  cleanup, LLM gateway calls.
* Containers run as non-root, expose only the ports they need, and take secrets from `.env` or Docker secrets.

---

## 10. Stack

| Part | Choice | Why |
|---|---|---|
| Backend | Python 3.12 (Ubuntu 24.04 LTS), FastAPI, SQLAlchemy 2, Pydantic 2 | Mature LDAP, Kerberos and ODBC libraries |
| Scheduled jobs | APScheduler in a separate `worker` container | Simple. Run a single worker; a queue is the next step if needed |
| Database | PostgreSQL 16 (SQLite for development and tests) | AD mirror, metrics, permissions, audit |
| Sessions, rate limits | Redis 7 | Sessions and sign-in rate limits |
| Frontend | React 19, TypeScript, Vite | Typing, simple build, static files in nginx |
| Agent | .NET 10 Worker Service (Windows service) | Native access to counters, services and logs |
| pbix toolkit | .NET 10, TOM + ADOMD.NET, MCP C# SDK | Microsoft's own Analysis Services libraries |
| SQL Server access | ODBC Driver 18 + `pyodbc` | Microsoft's official Linux driver |
| LLM | OpenAI-compatible HTTP API; official Anthropic SDK for the fallback | Works with internal and cloud models |
| Localization | Russian source strings with an English catalog (`frontend/src/i18n/en.json`, `backend/app/i18n/en.json`) | A test fails if a user-visible string has no translation |

---

## 11. What you need from your admins

1. **Keycloak**: confidential client `pbirs-hub`, redirect `https://<hub>/auth/callback`, PKCE S256, an
   *Audience* mapper for the client, `preferred_username` = sAMAccountName (or an `ad_guid` claim). See
   [AUTH.md](AUTH.md), section 9.
2. **AD**: service account `svc-pbirs-hub` (directory read), groups `PBIRS-Hub-Admins` and `PBIRS-Hub-Auditors`,
   the corporate CA for LDAPS.
3. **PBIRS**: System User and Browser on the root for `svc-pbirs-hub`; a keytab for Kerberos, or NTLM enabled.
4. **SQL Server**: a read-only login on `ReportServer`, TLS. See [SQL_SERVER.en.md](SQL_SERVER.en.md).
5. **Windows Server with PBIRS**: the agent installed as a service, outbound HTTPS to the hub.
6. **LLM** (optional): an OpenAI-compatible API address, a key, allowed models; and/or a key for the fallback LLM.

## 12. What to verify in your environment

* `ItemAction` values in `ExecutionLog3` for Power BI reports on your PBIRS version (opens, visual queries).
* `CacheRefreshPlans/History` fields and error status texts in your localization.
* The Desktop for Report Server workspace path on analyst PCs (`Power BI Desktop SSRS`).
* Whether your Desktop for Report Server supports `.pbip` (for visual editing).
* Kerberos from the container to PBIRS (SPN; delegation is not needed).

## 13. Rollout order

1. Start the hub in Docker (or try the demo first), check Keycloak sign-in and the AD fallback.
2. Connect the ReportServer database and the REST API, wait for the first catalog and permission sync.
3. Install the agent on the PBIRS server.
4. Grant access to the first group of analysts and check that they see only their folders.
5. Set up the LLM gateway and hand out `pbix-toolkit`.
6. Set up alerts.

## 14. Known limitations

* No database migration tool yet: new columns are added at startup, nothing is renamed or dropped. Alembic is
  planned.
* Run one `worker` container: scheduled collectors have no distributed lock.
* Alerts go to the addresses in settings; per-analyst delivery is not implemented.
* Visual editing through PBIR is not implemented.
* The Windows agent and `pbix-toolkit` are built and tested in CI, but have had limited testing on real
  Windows servers and Desktop installations.
