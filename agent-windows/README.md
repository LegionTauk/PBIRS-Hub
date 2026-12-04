# PBIRS Hub Agent (Windows)

**English** · [Русский](README.ru.md)

A Windows service for the Power BI Report Server machine. Every 30 seconds it sends to the hub:

* CPU, memory, free disk space;
* CPU and memory of PBIRS processes (`RSHostingService`, `ReportingServicesService`, the portal, `RSPowerBI`,
  `msmdsrv`);
* the state of the `PowerBIReportServer` service;
* PBIRS logs from `…\PBIRS\LogFiles`: `ReportServerService_*`, `RSPowerBI_*`, `RSPortal_*`, `RSHostingService_*`,
  `RSOffice_*`, `RSManagement_*`, `msmdsrv`. Log folders under the PBIRS folder (for example `ASEngine`) are found
  automatically by the same file prefixes. Errors and warnings are sent in full, with the exception stack trace
  (up to 30 000 characters). Informational lines about data refresh (start, stages, end, SessionID) are sent too.
  The Analysis Services log format of `msmdsrv.log` is supported, including UTF‑16 files. On the first run the agent
  picks up the last 8 MB of each log changed in the last 3 days.
* the Windows event log (Application, System): every entry of PBIRS and Analysis Services providers, and errors and
  warnings of other providers (Service Control Manager, .NET Runtime, Application Error…) that name a PBIRS service
  or process. On the first run, the last 24 hours.

The hub finds the report path in each entry, determines the cause and shows the analysis on the report page (the
PBIRS logs tab) and the refresh log of each failed data refresh.

Log settings in `appsettings.json`: `LogDirectory`, `ExtraLogDirectories`, `LogFileMasks` (file prefixes),
`AutoDiscoverLogs`, `LogMaxAgeDays`, `FirstReadMegabytes`, `SendWarnings`, `SendRefreshInfo`, `InfoPatterns`,
`LogPatterns`, `LogTimesUtc` (by default log times are treated as the server's local time). Event log:
`ReadEventLog`, `EventLogChannels`, `EventLogProviders`, `EventLogFirstHours`.

Outbound HTTPS to the hub only. No inbound ports are needed.

## Download

Each [GitHub release](https://github.com/LegionTauk/PBIRS-Hub/releases) has `pbirs-hub-agent-<version>.msi` and
`pbirs-hub-agent-<version>.zip` (the same MSI with `install.ps1`, `uninstall.ps1` and this README).

## Install

1. In the hub: Administration → Agents → server name (as in `$env:COMPUTERNAME`) → **Issue token**.
2. On the PBIRS server, as an administrator, either:
   * run `pbirs-hub-agent-<version>.msi` and enter the hub address and the token in the wizard; or
   * install silently:
     ```powershell
     msiexec /i pbirs-hub-agent-<version>.msi /qn HUBURL=https://pbirs-hub.corp.local TOKEN=huba_...
     ```
     `.\install.ps1 -HubUrl https://pbirs-hub.corp.local -Token huba_...` from the zip does the same and writes a log
     to `%TEMP%\pbirs-hub-agent-install.log`.
3. Data appears on the Server page within a minute.

The installer puts the agent in `C:\Program Files\PBIRS Hub Agent`, registers the `PbirsHubAgent` service
(LocalSystem, automatic start, restart on failure) and starts it. The service runs as LocalSystem because it reads
logs under Program Files and performance counters.

The hub address and the token are saved in `%ProgramData%\PbirsHubAgent\agent.json`, readable only by
administrators and SYSTEM. The token is not written to the installer log. Other settings are in
`appsettings.json` next to the exe; extra counters go to `Agent:ExtraCounters`. Values in `agent.json` win over
`appsettings.json`.

To change the address or the token later, as an administrator:

```powershell
& "C:\Program Files\PBIRS Hub Agent\PbirsHub.Agent.exe" configure --hub-url https://new-hub --token huba_...
Restart-Service PbirsHubAgent
```

## Upgrade

Run the new MSI (or `.\install.ps1` without parameters). The address and the token are kept, so there is nothing to
enter. Agents installed with the old `install.ps1` (before 0.5.0, in `C:\Program Files\PbirsHubAgent`) are moved to
the MSI by the new `install.ps1`, which carries over their address and token.

## Uninstall

Settings → Apps → **PBIRS Hub Agent** → Uninstall, or as an administrator:

```powershell
.\uninstall.ps1
# or
msiexec /x pbirs-hub-agent-<version>.msi /qn
```

This stops and removes the service, the program folder and `%ProgramData%\PbirsHubAgent` (address, token, log
positions). Revoke the token in the hub as well: Administration → Agents → revoke.

## Build

```powershell
dotnet publish -c Release -o publish                       # self-contained PbirsHub.Agent.exe
dotnet build installer -c Release -p:Version=0.5.0 -o msi   # the MSI (Windows, WiX v5 from NuGet)
```

.NET does not need to be installed on the server. The agent itself also builds on Linux with
`-p:EnableWindowsTargeting=true`; the MSI builds only on Windows. CI installs, upgrades and uninstalls the MSI on a
clean Windows runner (`installer/test-msi.ps1`).
