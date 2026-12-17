<#
.SYNOPSIS
    Go bo tac vu tu dong chay AI Smart Home khoi Windows Task Scheduler.
#>
param(
    [string]$TaskName = "AI_SmartHome_AutoStart",
    [switch]$StopRunning
)

$ErrorActionPreference = "Stop"

$existing = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
if ($existing) {
    Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false
    Write-Host "[OK] Da go bo tac vu Task Scheduler '$TaskName'."
} else {
    Write-Host "[INFO] Khong tim thay tac vu Task Scheduler '$TaskName' (co the da go truoc do)."
}

if ($StopRunning) {
    $ScriptDir  = Split-Path -Parent $MyInvocation.MyCommand.Path
    $BackendDir = Split-Path -Parent $ScriptDir
    $PidDir     = Join-Path $BackendDir "logs\pids"

    foreach ($pidName in @("cloudflared.pid", "fastapi.pid")) {
        $pidFile = Join-Path $PidDir $pidName
        if (Test-Path -LiteralPath $pidFile) {
            $procId = (Get-Content -Path $pidFile -Raw -ErrorAction SilentlyContinue).Trim()
            if ($procId -match "^\d+$") {
                Stop-Process -Id ([int]$procId) -Force -ErrorAction SilentlyContinue
                Write-Host "[OK] Da dung tien trinh $pidName (PID: $procId)."
            }
            Remove-Item -LiteralPath $pidFile -Force -ErrorAction SilentlyContinue
        }
    }
}
