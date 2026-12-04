# Installs or upgrades the PBIRS Hub agent from the MSI next to this script. Run as an administrator.
#   .\install.ps1 -HubUrl https://pbirs-hub.corp.local -Token huba_xxx   first install
#   .\install.ps1                                                         upgrade, keeps the address and token
# The same as: msiexec /i pbirs-hub-agent-<version>.msi /qn HUBURL=... TOKEN=...
# Agents installed by the old script (C:\Program Files\PbirsHubAgent) are moved to the MSI; their address and
# token are carried over.
param(
    [string] $HubUrl,
    [string] $Token,
    [string] $Msi
)
$ErrorActionPreference = "Stop"

$principal = [Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()
if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    throw "Run PowerShell as an administrator."
}
if (-not $Msi) {
    $Msi = Get-ChildItem -Path $PSScriptRoot -Filter "pbirs-hub-agent-*.msi" |
        Sort-Object { [version]($_.BaseName -replace '^pbirs-hub-agent-', '') } -Descending |
        Select-Object -First 1 -ExpandProperty FullName
    if (-not $Msi) { throw "pbirs-hub-agent-<version>.msi not found next to install.ps1." }
}

# Legacy install by the old script: take the address and token from its settings and remove it
$legacyDir = "C:\Program Files\PbirsHubAgent"
$legacyCfg = Join-Path $legacyDir "appsettings.json"
if (Test-Path $legacyCfg) {
    $old = (Get-Content $legacyCfg -Raw | ConvertFrom-Json).Agent
    if (-not $HubUrl) { $HubUrl = $old.HubUrl }
    if (-not $Token) { $Token = $old.Token }
    Write-Host "Moving the agent installed by the old script to the MSI..."
    if (Get-Service PbirsHubAgent -ErrorAction SilentlyContinue) {
        Stop-Service PbirsHubAgent -Force
        sc.exe delete PbirsHubAgent | Out-Null
        Start-Sleep 2
    }
    # kept until the MSI is in, so a failed install can be rolled back by hand
    $legacyBackup = "$legacyDir.old"
    if (Test-Path $legacyBackup) { Remove-Item $legacyBackup -Recurse -Force }
    Rename-Item $legacyDir (Split-Path $legacyBackup -Leaf)
}

$log = Join-Path $env:TEMP "pbirs-hub-agent-install.log"
$msiArgs = @("/i", "`"$Msi`"", "/qn", "/norestart", "/l*v", "`"$log`"")
if ($HubUrl) { $msiArgs += "HUBURL=`"$HubUrl`"" }
if ($Token) { $msiArgs += "TOKEN=`"$Token`"" }
$p = Start-Process msiexec.exe -ArgumentList $msiArgs -Wait -PassThru
switch ($p.ExitCode) {
    0 { }
    3010 { Write-Warning "Installed; Windows asks for a restart." }
    1603 { throw "Install failed (1603). Details: $log" }
    1638 { throw "This or a newer version is already installed." }
    default { throw "msiexec exited with code $($p.ExitCode). Details: $log" }
}
if ($legacyBackup) { Remove-Item $legacyBackup -Recurse -Force }
Get-Service PbirsHubAgent
