# Installs the PBIRS Hub agent as a Windows service. Run as an administrator on the PBIRS server.
#   .\install.ps1 -HubUrl https://pbirs-hub.corp.local -Token huba_xxx
param(
    [Parameter(Mandatory)] [string] $HubUrl,
    [Parameter(Mandatory)] [string] $Token,
    [string] $InstallDir = "C:\Program Files\PbirsHubAgent"
)
$ErrorActionPreference = "Stop"
New-Item -ItemType Directory -Force -Path $InstallDir | Out-Null
Copy-Item -Path "$PSScriptRoot\publish\*" -Destination $InstallDir -Recurse -Force

$cfgPath = Join-Path $InstallDir "appsettings.json"
$cfg = Get-Content $cfgPath -Raw | ConvertFrom-Json
$cfg.Agent.HubUrl = $HubUrl
$cfg.Agent.Token = $Token
$cfg | ConvertTo-Json -Depth 10 | Set-Content $cfgPath -Encoding UTF8

# only administrators and LocalSystem can read the token
icacls $cfgPath /inheritance:r /grant:r "SYSTEM:(R)" "BUILTIN\Administrators:(F)" | Out-Null

if (Get-Service PbirsHubAgent -ErrorAction SilentlyContinue) {
    Stop-Service PbirsHubAgent
    sc.exe delete PbirsHubAgent | Out-Null
    Start-Sleep 2
}
New-Service -Name PbirsHubAgent -DisplayName "PBIRS Hub Agent" `
    -BinaryPathName "`"$InstallDir\PbirsHub.Agent.exe`"" -StartupType Automatic `
    -Description "Sends metrics, service state and PBIRS log errors to PBIRS Hub" | Out-Null
sc.exe failure PbirsHubAgent reset= 86400 actions= restart/60000/restart/60000/restart/300000 | Out-Null
Start-Service PbirsHubAgent
Get-Service PbirsHubAgent
