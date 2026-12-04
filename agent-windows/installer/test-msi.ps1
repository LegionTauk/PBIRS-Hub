# CI check of the agent MSI on a clean Windows runner: install, upgrade, uninstall.
#   .\test-msi.ps1 -Msi pbirs-hub-agent-0.5.0.msi -UpgradeMsi pbirs-hub-agent-99.0.0.msi
param(
    [Parameter(Mandatory)] [string] $Msi,
    [Parameter(Mandatory)] [string] $UpgradeMsi
)
$ErrorActionPreference = "Stop"
$Msi = (Resolve-Path $Msi).Path
$UpgradeMsi = (Resolve-Path $UpgradeMsi).Path
$token = "huba_ci_secret_" + [guid]::NewGuid().ToString("N")
$hub = "https://pbirs-hub.invalid"
$config = Join-Path $env:ProgramData "PbirsHubAgent\agent.json"
$regKey = "HKLM:\SOFTWARE\PBIRS Hub\Agent"
$installDir = "C:\Program Files\PBIRS Hub Agent"

function Invoke-Msi([string[]] $arguments, [string] $log) {
    $p = Start-Process msiexec.exe -ArgumentList ($arguments + @("/qn", "/norestart", "/l*v", "`"$log`"")) -Wait -PassThru
    if ($p.ExitCode -ne 0) {
        Get-Content $log -Tail 80
        throw "msiexec $($arguments -join ' ') exited with $($p.ExitCode)"
    }
    if (Select-String -Path $log -Pattern $token -SimpleMatch -Quiet) { throw "The token leaked into $log" }
}
function Assert($condition, [string] $message) { if (-not $condition) { throw "FAILED: $message" } }

Write-Host "--- A silent install without parameters is refused"
$p = Start-Process msiexec.exe -ArgumentList "/i", "`"$Msi`"", "/qn", "/l*v", "`"$PWD\refused.log`"" -Wait -PassThru
Assert ($p.ExitCode -ne 0) "install without HUBURL and TOKEN must fail"
Assert (-not (Get-Service PbirsHubAgent -ErrorAction SilentlyContinue)) "no service after a refused install"

Write-Host "--- Install"
Invoke-Msi @("/i", "`"$Msi`"", "HUBURL=$hub/", "TOKEN=$token") "$PWD\install.log"
$svc = Get-CimInstance Win32_Service -Filter "Name='PbirsHubAgent'"
Assert $svc "service exists"
Assert ($svc.StartMode -eq "Auto") "service starts automatically"
Assert ($svc.StartName -eq "LocalSystem") "service runs as LocalSystem"
Assert (Test-Path "$installDir\PbirsHub.Agent.exe") "exe installed"
$cfg = (Get-Content $config -Raw | ConvertFrom-Json).Agent
Assert ($cfg.HubUrl -eq $hub) "HubUrl saved without the trailing slash, got '$($cfg.HubUrl)'"
Assert ($cfg.Token -eq $token) "token saved"
$acl = (Get-Acl $config).Access | ForEach-Object { $_.IdentityReference.Value }
Assert (-not ($acl | Where-Object { $_ -match 'Users|Everyone' })) "config readable by admins and SYSTEM only: $($acl -join ', ')"
Assert ((Get-ItemProperty $regKey).HubUrl -eq "$hub/") "hub address remembered for upgrades"
$deadline = (Get-Date).AddSeconds(30)
while ((Get-Service PbirsHubAgent).Status -ne "Running" -and (Get-Date) -lt $deadline) { Start-Sleep 1 }
Assert ((Get-Service PbirsHubAgent).Status -eq "Running") "service is running"
Start-Sleep 5
Assert ((Get-Service PbirsHubAgent).Status -eq "Running") "service keeps running with an unreachable hub"

Write-Host "--- Upgrade without parameters keeps the address and token"
Invoke-Msi @("/i", "`"$UpgradeMsi`"") "$PWD\upgrade.log"
$cfg = (Get-Content $config -Raw | ConvertFrom-Json).Agent
Assert ($cfg.Token -eq $token) "token kept on upgrade"
Assert ($cfg.HubUrl -eq $hub) "address kept on upgrade"
$products = Get-ItemProperty "HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\*" |
    Where-Object DisplayName -eq "PBIRS Hub Agent"
Assert (@($products).Count -eq 1) "one entry in Apps after the upgrade, found $(@($products).Count)"
Assert ((Get-Service PbirsHubAgent).Status -in "Running", "StartPending") "service running after the upgrade"

Write-Host "--- Uninstall"
Invoke-Msi @("/x", "`"$UpgradeMsi`"") "$PWD\uninstall.log"
Assert (-not (Get-Service PbirsHubAgent -ErrorAction SilentlyContinue)) "service removed"
Assert (-not (Test-Path $installDir)) "program folder removed"
Assert (-not (Test-Path (Split-Path $config))) "ProgramData folder with the token removed"
Assert (-not (Test-Path $regKey)) "registry key removed"
Write-Host "MSI install, upgrade and uninstall: OK"
