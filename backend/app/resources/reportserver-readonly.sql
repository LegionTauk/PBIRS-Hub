/* PBIRS Hub: read-only access to the ReportServer catalog database.
   Run on the SQL Server instance that hosts the ReportServer database (SSMS / sqlcmd),
   as a member of sysadmin or securityadmin + db_owner of ReportServer.

   Choose ONE of the two logins below:
     A. SQL login (simplest; works from the Linux container out of the box)
     B. Windows/AD service account (requires Kerberos in the container)
   Replace the password / account name before running. */

USE [master];
GO

/* ---------- A. SQL login ---------- */
IF NOT EXISTS (SELECT 1 FROM sys.server_principals WHERE name = N'pbirs_hub_ro')
    CREATE LOGIN [pbirs_hub_ro]
        WITH PASSWORD = N'<CHANGE-ME: long random password>',
             DEFAULT_DATABASE = [ReportServer],
             CHECK_POLICY = ON, CHECK_EXPIRATION = OFF;
GO

/* ---------- B. AD service account (instead of A) ----------
IF NOT EXISTS (SELECT 1 FROM sys.server_principals WHERE name = N'CORP\svc-pbirs-hub')
    CREATE LOGIN [CORP\svc-pbirs-hub] FROM WINDOWS WITH DEFAULT_DATABASE = [ReportServer];
GO
*/

/* If your ReportServer database has another name (e.g. ReportServer$PBIRS), change it here. */
USE [ReportServer];
GO

IF NOT EXISTS (SELECT 1 FROM sys.database_principals WHERE name = N'pbirs_hub_ro')
    CREATE USER [pbirs_hub_ro] FOR LOGIN [pbirs_hub_ro];   -- for B: FOR LOGIN [CORP\svc-pbirs-hub]
GO

/* Least privilege: only the objects the hub reads. Nothing is ever written. */
GRANT SELECT ON dbo.ExecutionLog3   TO [pbirs_hub_ro];  -- report views, durations, errors
GRANT SELECT ON dbo.Catalog         TO [pbirs_hub_ro];  -- folders, reports, datasets
GRANT SELECT ON dbo.PolicyUserRole  TO [pbirs_hub_ro];  -- who has access to what
GRANT SELECT ON dbo.Users           TO [pbirs_hub_ro];
GRANT SELECT ON dbo.Roles           TO [pbirs_hub_ro];
GRANT SELECT ON dbo.ConfigurationInfo TO [pbirs_hub_ro]; -- optional: lets the hub check execution log settings
GRANT SELECT ON dbo.SubscriptionHistory TO [pbirs_hub_ro]; -- optional: full text of data refresh errors when the REST API omits it
GO

/* Alternative (broader, if your DBA prefers a role): ALTER ROLE db_datareader ADD MEMBER [pbirs_hub_ro]; */

/* ---------- Check that PBIRS writes the execution log ----------
   EnableExecutionLogging must be True; ExecutionLogDaysKept = how many days PBIRS keeps (default 60).
   The hub copies the log every few minutes and keeps it for «retention_days», so the PBIRS value can stay small. */
SELECT Name, Value FROM dbo.ConfigurationInfo
WHERE Name IN (N'EnableExecutionLogging', N'ExecutionLogDaysKept');
GO

/* ---------- Verify as the new login ---------- */
EXECUTE AS LOGIN = N'pbirs_hub_ro';
SELECT COUNT(*) AS catalog_items FROM dbo.Catalog;
SELECT COUNT(*) AS executions_24h FROM dbo.ExecutionLog3 WHERE TimeStart > DATEADD(day, -1, SYSDATETIME());
SELECT TOP (1) u.UserName, r.RoleName
FROM dbo.PolicyUserRole AS pur JOIN dbo.Users AS u ON u.UserID = pur.UserID JOIN dbo.Roles AS r ON r.RoleID = pur.RoleID;
REVERT;
GO
