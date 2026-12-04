# SQL Server setup for PBIRS Hub

**English** · [Русский](SQL_SERVER.md)

The hub reads the PBIRS catalog database **ReportServer** directly. Only that database has:

* the execution log `ExecutionLog3`: who opened a report and when, how long it took, broken down by phase, and
  which error it failed with;
* report permissions (`PolicyUserRole`, `Users`, `Roles`). The hub uses them to show each person only their
  own reports.

Without SQL access the hub falls back to the PBIRS REST API. You will see the catalog, refresh plans and
subscriptions, but not execution times, views or errors.

The hub only reads. It never writes to or changes the ReportServer database.

## 1. What you need from the SQL Server admin

| What | Why |
|---|---|
| A read-only login (a SQL login or an AD service account) | The hub connects with it |
| `SELECT` on 5–6 objects of the ReportServer database | See the script below |
| The instance TCP port open from the hub server | Usually 1433 |
| A SQL Server certificate the hub trusts | Encryption with `Encrypt=yes` |
| PBIRS execution logging turned on | The source of all analytics |

## 2. Login and permissions: ready-made script

The hub generates the script: **Settings → PBIRS → What to configure on SQL Server → Download .sql**. The login
and database name are filled in from your connection string. In the source tree it is
[`backend/app/resources/reportserver-readonly.sql`](../backend/app/resources/reportserver-readonly.sql).
The SQL Server admin runs it in SSMS or with sqlcmd. Before running it:

1. Set a long random password in `CREATE LOGIN`.
2. If the database is not called `ReportServer` (for example `ReportServer$PBIRS`), fix `USE [ReportServer]`.
3. To use an AD account instead of a SQL login, uncomment block B. The container then needs Kerberos, see
   section 6.

The script grants `SELECT` only on the objects the hub needs:

```sql
GRANT SELECT ON dbo.ExecutionLog3     TO [pbirs_hub_ro];
GRANT SELECT ON dbo.Catalog           TO [pbirs_hub_ro];
GRANT SELECT ON dbo.PolicyUserRole    TO [pbirs_hub_ro];
GRANT SELECT ON dbo.Users             TO [pbirs_hub_ro];
GRANT SELECT ON dbo.Roles             TO [pbirs_hub_ro];
GRANT SELECT ON dbo.ConfigurationInfo TO [pbirs_hub_ro];  -- optional
GRANT SELECT ON dbo.SubscriptionHistory TO [pbirs_hub_ro]; -- optional: full text of data refresh errors
```

`ExecutionLog3` is a view. A grant on the view is enough; you don't need a grant on `ExecutionLogStorage`,
because both have the same owner (`dbo`).

If it is easier for the admin to grant a role, `ALTER ROLE db_datareader ADD MEMBER [pbirs_hub_ro];` also works.
It is broader than needed, but still read-only.

At the end the script checks access as the new login (`EXECUTE AS LOGIN`). All three queries must return rows
without errors.

## 3. PBIRS execution log

Check in the ReportServer database:

```sql
SELECT Name, Value FROM dbo.ConfigurationInfo
WHERE Name IN (N'EnableExecutionLogging', N'ExecutionLogDaysKept');
```

* `EnableExecutionLogging` must be `True`. Otherwise turn it on in SSMS: connect to Reporting Services → server
  properties → Logging → "Enable report execution logging".
* `ExecutionLogDaysKept` is how many days PBIRS keeps the log (60 by default). The hub copies the log every few
  minutes and keeps it as long as **Settings → General → Keep history, days** says, so you don't need to raise
  the PBIRS value.

On the first connection the hub loads all the history available in `ExecutionLog3`.

## 4. Network and port

* The default port is 1433. A **named instance** (`SQLSRV\PBIRS`) uses a dynamic port that clients look up
  through SQL Browser on UDP 1434. UDP 1434 is usually blocked between networks, so put the port in the
  connection string explicitly: `SERVER=sqlsrv.corp.local,50123`.

  To find the port on SQL Server:

  ```sql
  SELECT DISTINCT local_tcp_port FROM sys.dm_exec_connections WHERE local_tcp_port IS NOT NULL;
  ```

  It is also shown in SQL Server Configuration Manager → Protocols → TCP/IP → IPAll.
* Allow TCP from the hub server to that port on the firewall.
* Check from the hub server that the port is open:

  ```bash
  docker compose exec api python -c "import socket; socket.create_connection(('sqlsrv.corp.local', 1433), 5); print('ok')"
  ```

## 5. Connection string

**Settings → PBIRS → ReportServer connection string**. The string is stored encrypted.

```
DRIVER={ODBC Driver 18 for SQL Server};SERVER=sqlsrv.corp.local,1433;DATABASE=ReportServer;UID=pbirs_hub_ro;PWD=<password>;Encrypt=yes;TrustServerCertificate=no
```

* `ODBC Driver 18` encrypts the connection and verifies the SQL Server certificate by default. If the
  certificate comes from a corporate CA, add the CA root certificate in **Settings → CA certificates**.
* `TrustServerCertificate=yes` turns certificate verification off. Use it only briefly, to confirm the
  certificate is the problem.
* The name in `SERVER=` must match the name in the SQL Server certificate (CN or SAN). Connecting by IP address
  fails verification.

After saving, click **Check SQL**. The hub checks DNS, TCP, login, permission on every table and the execution
log step by step, and suggests a fix for every error.

## 6. AD account instead of a SQL login (optional)

The container runs on Linux, so Windows authentication goes through Kerberos:

1. Prepare a keytab for the service account and `deploy/krb5.conf`, as for PBIRS access (see `deploy/README.md`).
2. SQL Server needs the SPN `MSSQLSvc/sqlsrv.corp.local:1433`. A domain admin checks it with
   `setspn -L <SQL Server service account>`.
3. Use a connection string without UID and PWD: `...;Trusted_Connection=yes;Encrypt=yes`.

If Kerberos is a struggle, use a SQL login. It is read-only and just as good.

## 7. Common errors

| Error | Cause and fix |
|---|---|
| `HYT00 Login timeout expired` | SQL Server did not answer within 10 s. Wrong name or port, the port is blocked by a firewall, or a named instance without an explicit port (UDP 1434 blocked). See section 4. |
| `08001 ... TCP Provider: Error code 0x2749` / `Connection refused` | The port is closed or SQL Server doesn't listen on TCP. Enable the TCP/IP protocol in Configuration Manager. |
| `28000 Login failed for user` | Wrong password; SQL logins are off ("Windows only" mode, switch to mixed mode); or the login is locked by the password policy. |
| `certificate verify failed` / `SSL Provider` | The hub doesn't trust the SQL Server certificate. Add the root CA in "CA certificates" or connect using the name from the certificate. |
| `42000 ... SELECT permission was denied on the object 'X'` | `GRANT SELECT` on X is missing. Run the script from section 2. |
| `Cannot open database "ReportServer"` | The database has another name, or the login has no user in that database. |
| Connected, but `ExecutionLog3` is empty | PBIRS execution logging is off (section 3), or nobody has opened a report yet. |
