# Monitoring several PBIRS servers

[Русский](MULTI_SERVER.ru.md)

One PBIRS Hub can watch any number of Power BI Report Server instances: head office and branches, production and
test, or one server per business unit. Every view, refresh, subscription, log line, probe and alert is stored
with the server it came from, so you can look at all servers together or pick one.

![Servers](screenshots/servers.png)

## What you get

* **Servers page**: a card per server with reports, views, users, error rate, average render time, failed
  refreshes and subscriptions, open alerts. Admins and auditors also see probe latency, API availability, agent
  status (CPU, memory) and failing collectors. The card colour sums it up: green, amber or red.
* **Server picker** in the menu (it appears once there are two or more servers). "All servers" shows everything
  together; picking a server narrows every page (Overview, Reports, Refreshes, Subscriptions, Usage, Alerts,
  Server) and every Excel export to that server.
* With "All servers", report lists show a server tag next to each path. Two servers can have the same path
  (`/Finance/P&L`); they are separate reports with separate statistics.
* Alerts carry the server, and emails and webhooks name it.

## Adding a server

1. Open **Servers → Add server** (admins only).
2. Fill in:
   * **Id**: a short slug, for example `branch-spb`. It is used in URLs and cannot be changed later.
   * **Name**: how the server appears in the UI and in alerts.
   * **PBIRS address** without `/reports`, for example `https://pbirs-spb.corp.local`.
   * **Authentication**: Kerberos uses the hub's keytab (the same service account must have rights on this
     server, and the server needs an SPN); NTLM takes its own account and password.
   * **ReportServer connection string**: a read-only SQL login on this server's `ReportServer` database
     ([SQL_SERVER.en.md](SQL_SERVER.en.md)). Without it the catalog and permissions are read through the REST
     API, but there is no view log (ExecutionLog3), so no views, render times or errors.
3. Press **Test REST API** and **Test SQL**. Both work on unsaved values.
4. Save. The worker picks the server up on its next tick (within about 20 seconds).

The main server is still configured in **Settings → Power BI Report Server**, as before. Its display name is
the *Main server name* setting.

Passwords and connection strings of additional servers are encrypted in the database with `HUB_SECRET_KEY`,
the same way as other secrets. Every create, update, test and delete is written to the audit log.

## Agent on each server

Issue a token per server in **Administration → Agents** and pick the server in the list. The token is bound to
that server: metrics, Windows services and PBIRS log lines from this agent are stored under it, and log lines
are linked to reports from that server's catalog.

## Permissions

Analysts see a report only if they have rights on it **in the PBIRS server where it is published**. Rights on
`/Finance` in the head office do not open `/Finance` in a branch. Hub grants and their folder scopes apply to all
servers.

Analysts see the list of servers and the numbers for their own reports only; server addresses, probes and
agents are visible to admins and auditors.

## Collection

The worker runs each collector (catalog, executions, refreshes, subscriptions, probes) for every enabled server,
one after another, with the intervals from the settings. Each server has its own collector state
(`executions@branch-spb`) and its own ExecutionLog3 cursor, so a slow or broken server does not affect the
others. Turn collection off with the *Collect data from this server* switch; the data already collected stays.

## Removing a server

**Delete** removes the server from the list and revokes its agent tokens. Tick *Also delete collected data* to
remove its views, catalog, refreshes, subscriptions, logs, metrics and alerts. Without it the data stays and
the server is still shown (as "collection off") until the data ages out (`retention_days`) or is deleted.

## Upgrading from 0.8

Nothing to do. On start the hub adds a `server` column to the monitoring tables; existing rows belong to the main
server (`default`). On PostgreSQL the primary keys of the catalog, refresh and subscription tables are rebuilt to
include the server. Open alerts, collector cursors and the API stay as they were: the `server` parameter is
optional and defaults to all servers (lists) or the main server (a single report).

## API

| Endpoint | |
|---|---|
| `GET /api/servers?hours=24` | Summary per server |
| `GET /api/reports?server=<id>` (and overview, usage, refreshes, subscriptions, alerts, executions, insights, server, exports) | Narrow to one server; empty means all |
| `GET /api/reports/detail?path=…&server=<id>` | A report is identified by server and path; `server` defaults to `default` |
| `GET/POST /api/admin/servers`, `PUT /api/admin/servers/{id}`, `POST /api/admin/servers/{id}/delete`, `POST /api/admin/servers/test` | Manage servers (admins) |
| `POST /api/admin/agents` with `"server": "<id>"` | Agent token bound to a server |
