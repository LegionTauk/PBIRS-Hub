# PBIRS Hub Agent (Windows)

**English** · [Русский](README.ru.md)

A Windows service for the Power BI Report Server machine. Every 30 seconds it sends to the hub:

* CPU, memory, free disk space;
* CPU and memory of PBIRS processes (`RSHostingService`, `ReportingServicesService`, the portal, `RSPowerBI`,
  `msmdsrv`);
* the state of the `PowerBIReportServer` service;
* PBIRS logs from `…\PBIRS\LogFiles`: `ReportServerService_*`, `RSPowerBI_*`, `RSPortal_*`, `RSHostingService_*`,
  `RSOffice_*`, `RSManagement_*`, `msmdsrv`. Errors (`e`) and warnings (`w`) are sent in full, with the exception
  stack trace. On the first run the agent picks up the last 2 MB of each log. The hub finds the report path in
  each entry, determines the cause and shows the analysis on the report page (the PBIRS logs tab).

Log settings in `appsettings.json`: `LogDirectory`, `ExtraLogDirectories`, `LogFileMasks` (file prefixes),
`SendWarnings`, `LogTimesUtc` (by default log times are treated as the server's local time).

Outbound HTTPS to the hub only. No inbound ports are needed.

## Download

Each [GitHub release](https://github.com/LegionTauk/PBIRS-Hub/releases) has `pbirs-hub-agent-<version>.zip`.

## Build

```powershell
dotnet publish -c Release -o publish
```

This produces a self-contained `PbirsHub.Agent.exe`; .NET does not need to be installed on the server. On Linux
add `-p:EnableWindowsTargeting=true`.

## Install

1. In the hub: Administration → Agents → server name (as in `$env:COMPUTERNAME`) → **Issue token**.
2. On the PBIRS server, as an administrator:
   ```powershell
   .\install.ps1 -HubUrl https://pbirs-hub.corp.local -Token huba_...
   ```
3. Data appears on the Server page within a minute.

The service runs as LocalSystem (needed to read logs under Program Files and performance counters). The token in
`appsettings.json` is readable only by administrators and SYSTEM. Extra counters go to `Agent:ExtraCounters`.
