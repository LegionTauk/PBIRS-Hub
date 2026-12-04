# Removes the PBIRS Hub agent: the service, the program files, and the saved address, token and log positions
# in %ProgramData%\PbirsHubAgent. Run as an administrator. The same as Settings → Apps → PBIRS Hub Agent → Uninstall.
#   .\uninstall.ps1
$ErrorActionPreference = "Stop"

$principal = [Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()
if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    throw "Run PowerShell as an administrator."
}

$keys = "HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\*",
        "HKLM:\SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall\*"
$products = Get-ItemProperty $keys -ErrorAction SilentlyContinue |
    Where-Object { $_.DisplayName -eq "PBIRS Hub Agent" -and $_.PSChildName -match '^\{' }
foreach ($product in $products) {
    $log = Join-Path $env:TEMP "pbirs-hub-agent-uninstall.log"
    $p = Start-Process msiexec.exe -ArgumentList "/x", $product.PSChildName, "/qn", "/norestart", "/l*v", "`"$log`"" `
        -Wait -PassThru
    if ($p.ExitCode -notin 0, 3010) { throw "msiexec exited with code $($p.ExitCode). Details: $log" }
}

# An agent installed by the old script, without the MSI
if (Get-Service PbirsHubAgent -ErrorAction SilentlyContinue) {
    Stop-Service PbirsHubAgent -Force
    sc.exe delete PbirsHubAgent | Out-Null
}
foreach ($dir in "C:\Program Files\PbirsHubAgent", (Join-Path $env:ProgramData "PbirsHubAgent")) {
    if (Test-Path $dir) { Remove-Item $dir -Recurse -Force }
}
Write-Host "PBIRS Hub Agent removed."
