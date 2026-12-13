# receiver_watchdog.ps1
# Checks that the three pc1 HTTP receivers are listening on the
# Tailscale IP, and restarts their scheduled tasks when one is down.
#   8190 pc1-control-receiver
#   8191 login-receiver
#   8192 claude-inbox-receiver
# Registered by setup_watchdog.ps1 to run every 5 minutes.
# NOTE: keep this file ASCII-only (PowerShell 5.1 encoding issue).

$ErrorActionPreference = 'SilentlyContinue'
$ip = '100.104.91.121'
$logFile = Join-Path $PSScriptRoot 'watchdog_log.txt'

$targets = @(
    @{ Port = 8190; Task = 'pc1-control-receiver' },
    @{ Port = 8191; Task = 'login-receiver' },
    @{ Port = 8192; Task = 'claude-inbox-receiver' }
)

foreach ($t in $targets) {
    $listening = Get-NetTCPConnection -LocalAddress $ip -LocalPort $t.Port -State Listen -ErrorAction SilentlyContinue
    if (-not $listening) {
        $task = Get-ScheduledTask -TaskName $t.Task -ErrorAction SilentlyContinue
        if ($task) {
            $stamp = Get-Date -Format 'yyyy-MM-dd HH:mm:ss'
            if ($task.State -ne 'Running') {
                Start-ScheduledTask -TaskName $t.Task
                Add-Content -Path $logFile -Value "$stamp port $($t.Port) down -> started task $($t.Task)" -Encoding UTF8
            } else {
                Add-Content -Path $logFile -Value "$stamp port $($t.Port) down but task $($t.Task) already Running (starting up?)" -Encoding UTF8
            }
        }
    }
}
