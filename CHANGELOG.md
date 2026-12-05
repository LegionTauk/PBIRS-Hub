# Changelog

All notable changes to this project are listed here. Versions follow [Semantic Versioning](https://semver.org/).

## Unreleased

* **Tidier admin forms.** Every input, select and button has the same height, focus ring and disabled look. Inline
  forms on Administration, Servers and Settings put a label above each field and line buttons up with the fields.
  Yes/no settings show as a framed checkbox the same height as a text field, long lists take the full width, and
  the "default" tag is no longer repeated on every field (only "changed in admin" and "from .env" are shown).
  The Servers form has its Test, Cancel and Save buttons in one footer row.

## 0.9.0 (2026-12-04)

* **Agent installer (agent 0.5.0).** The Windows agent ships as an MSI: a wizard that asks for the hub address and
  the token, or a silent install with `msiexec /i … /qn HUBURL=… TOKEN=…`. Upgrades keep the address and the token;
  uninstall (Settings → Apps, `msiexec /x` or `uninstall.ps1`) removes the service, the files and the saved token.
  The address and the token live in `%ProgramData%\PbirsHubAgent\agent.json` (administrators and SYSTEM only), never
  in the installer log. `install.ps1` now wraps the MSI and moves agents installed by the old script. CI installs,
  upgrades and uninstalls the MSI on a clean Windows runner.
* Dependencies: GitHub Actions (checkout 7, setup-buildx 4, login 4, metadata 6) and the agent's .NET packages
  11.0.0.

* **Several PBIRS servers in one hub.** Add servers on the new Servers page (address, Kerberos or NTLM,
  ReportServer connection string, with "Test" on unsaved values). Each server gets a health card: views, error
  rate, failed refreshes and subscriptions, alerts, probes, availability, agent and collector status.
* A server picker in the menu narrows every page and Excel export to one server; "All servers" shows them
  together with a server tag next to each report.
* Every monitoring row has a `server` column. Reports, permissions, refreshes, subscriptions, logs and alerts are
  keyed by server and path, so the same path on two servers stays separate. Analysts see a report only with
  rights on it in that server's PBIRS.
* Agent tokens are bound to a server. Alerts name the server in emails and webhooks.
* The worker collects from each enabled server with its own state and ExecutionLog3 cursor.
* Upgrade is automatic: existing data belongs to the main server (`default`); on PostgreSQL the catalog,
  refresh and subscription primary keys are rebuilt to include the server.
* Demo data includes a second server ("Branch office").
* See [docs/MULTI_SERVER.md](docs/MULTI_SERVER.md).
* Data refresh: the hub now keeps the full error text that PBIRS shows under "Show error details" (SessionID and
  the engine errors `[0] … [N]`). It reads the `Details` field of the refresh plan history (REST API) and, if that
  is empty, `dbo.SubscriptionHistory` in the ReportServer database (optional `GRANT SELECT`, added to the SQL
  script). Runs collected before the upgrade are filled in on the next collection.
* Each failed refresh shows the first error, the full text and a refresh log: PBIRS log lines with its SessionID
  or written during the run (RSPowerBI, msmdsrv and others; lines that don't name the report are shown to
  admins and auditors only).
* Recommendations, the log analysis and the AI conclusion use the first error from the full text, not the generic
  "Several errors occured during data refresh". New rule: the data source closed the connection.

* Windows agent 0.4.0 collects much more:
  * `msmdsrv.log` (Analysis Services format, also UTF‑16), which was dropped before;
  * informational lines about data refresh (start, stages, end, SessionID), not only errors and warnings;
  * the Windows event log: PBIRS and Analysis Services providers, plus service crashes and .NET errors that name a
    PBIRS service or process;
  * log folders under the PBIRS folder (`ASEngine` and others) found automatically;
  * larger limits: entries up to 30 000 characters, 8 MB of tail on the first run, files changed in the last 3 days.
* Hub: accepts up to 2 000 log lines per agent batch. Informational log lines are kept for `LOG_INFO_RETENTION_DAYS`
  (30 by default). The Server page still lists only errors and warnings, and the report's logs tab gets a filter
  for informational lines.

## 0.8.0 (2026-12-02)

First public release.

* Demo mode: `docker compose -f docker-compose.demo.yml up -d --build` starts the hub with 30 days of sample data,
  no PBIRS needed. Also `DEMO_MODE=true` or `python -m app.manage demo`.
* All documentation in English (Russian versions kept as `*.ru.md`), CONTRIBUTING, SECURITY, MIT license.
* `install.sh`, `.env.example` and config comments are in English.
* GitHub Actions: tests on SQLite and PostgreSQL, frontend type check and build, agent build; release workflow
  publishes container images to GHCR and the Windows agent zip.
* Windows agent 0.3.0: log messages are in English.

## 0.7.0

* English user interface with a RU / EN switch. Analysis texts, recommendations, Excel exports and AI answers
  follow the selected language. Alert language is a separate setting.
* A test fails if a user-visible string has no English translation.

## 0.6.0

* SQL Server setup guide and a generated read-only grant script ("Settings → PBIRS").
* "Test SQL" checks SELECT permission per table and whether PBIRS execution logging is on.
* AI explanation fallback chain: internal LLM, then an external LLM (Anthropic or OpenAI-compatible) with
  masking of logins, hosts, emails and IPs, then a rule-based analysis.

## 0.5.x

* Report page with tabs: analysis and recommendations, views and errors, PBIRS logs, refreshes and subscriptions.
* PBIRS log analysis from the Windows agent (agent 0.2.0, self-contained).
* Storage usage in "Settings → General" with manual cleanup and optional VACUUM FULL (0.5.2).
* Fixed a PostgreSQL-only error on the report list; tests run on both SQLite and PostgreSQL (0.5.1).

## 0.4.0

* "Analysis and recommendations" page across all reports: error rates and causes, new errors, errors for a
  single user, failing refreshes and subscriptions, slow and unused reports.
* Excel export.

## 0.3.0

* Report analytics: views, users, render time percentiles, error rate.
* Catalog and permissions fall back to the PBIRS REST API when the ReportServer database is not reachable.

## 0.2.x

* Admin UI for sign-in and catalog: Keycloak, Active Directory, roles, CA certificates, local accounts,
  employee photos, user check, change log with reason, confirmation for risky changes, four-eyes approval
  and rollback.
* Fixed a PostgreSQL error for users with no accessible reports (0.2.1).

## 0.1.0

* First version: FastAPI backend, React frontend, collectors for PBIRS REST API and the ReportServer database,
  Windows agent, alerts, pbix toolkit, lightweight deployment package.
