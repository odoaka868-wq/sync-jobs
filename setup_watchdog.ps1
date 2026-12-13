# setup_watchdog.ps1
# One-time setup on pc1:
#   1. Starts the three receiver tasks right away
#      (pc1-control-receiver / login-receiver / claude-inbox-receiver).
#   2. Registers receiver_watchdog.ps1 as scheduled task
#      'receiver-watchdog', repeating every 5 minutes, so a dead
#      receiver is restarted automatically from now on.
# Run ONCE from an elevated (Administrator) PowerShell, in the folder
# that contains receiver_watchdog.ps1:
#   powershell -ExecutionPolicy Bypass -File .\setup_watchdog.ps1
# NOTE: keep this file ASCII-only (PowerShell 5.1 encoding issue).

$ErrorActionPreference = 'Stop'
$watchdog = Join-Path $PSScriptRoot 'receiver_watchdog.ps1'
if (-not (Test-Path $watchdog)) {
    throw "receiver_watchdog.ps1 not found next to this script: $watchdog"
}

# 1. Start the receivers now (fixes a current outage immediately).
foreach ($name in 'pc1-control-receiver', 'login-receiver', 'claude-inbox-receiver') {
    $t = Get-ScheduledTask -TaskName $name -ErrorAction SilentlyContinue
    if ($t) {
        if ($t.State -ne 'Running') {
            Start-ScheduledTask -TaskName $name
            Write-Host "started: $name"
        } else {
            Write-Host "already running: $name"
        }
    } else {
        Write-Host "task not found (skipped): $name"
    }
}

# 2. Register the watchdog: every 5 minutes, indefinitely.
$action = New-ScheduledTaskAction -Execute 'powershell.exe' `
    -Argument "-ExecutionPolicy Bypass -WindowStyle Hidden -File `"$watchdog`""
$trigger = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(1) `
    -RepetitionInterval (New-TimeSpan -Minutes 5) `
    -RepetitionDuration (New-TimeSpan -Days 3650)
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries -MultipleInstances IgnoreNew `
    -ExecutionTimeLimit (New-TimeSpan -Minutes 2) -StartWhenAvailable
$principal = New-ScheduledTaskPrincipal -UserId $env:USERNAME -RunLevel Highest
Register-ScheduledTask -TaskName 'receiver-watchdog' -Action $action `
    -Trigger $trigger -Settings $settings -Principal $principal -Force | Out-Null

# 3. Run the watchdog once now and report port state.
& $watchdog
Start-Sleep -Seconds 5
foreach ($port in 8190, 8191, 8192) {
    $ok = Get-NetTCPConnection -LocalAddress '100.104.91.121' -LocalPort $port -State Listen -ErrorAction SilentlyContinue
    if ($ok) { Write-Host "port $port : LISTENING" } else { Write-Host "port $port : not listening yet (watchdog will keep retrying every 5 min)" }
}
Write-Host 'receiver-watchdog registered (every 5 min). Setup done.'
