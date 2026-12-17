<#
.SYNOPSIS
    Dang ky tac vu tu dong chay ngam AI Smart Home khi dang nhap Windows (Task Scheduler).
.DESCRIPTION
    Chi chay file nay khi ban muon Windows tu dong khoi dong Ollama + FastAPI + Cloudflare Tunnel
    moi khi mo may va dang nhap. Khong can cua so terminal mo thu cong.
#>
param(
    [string]$TaskName = "AI_SmartHome_AutoStart",
    [switch]$SkipTunnel
)

$ErrorActionPreference = "Stop"

$ScriptDir   = Split-Path -Parent $MyInvocation.MyCommand.Path
$StartScript = Join-Path $ScriptDir "start_background.ps1"

if (-not (Test-Path -LiteralPath $StartScript)) {
    Write-Error "Khong tim thay file khoi chay nen: $StartScript"
    exit 1
}

$argString = "-NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File `"$StartScript`""
if ($SkipTunnel) {
    $argString += " -SkipTunnel"
}

$action = New-ScheduledTaskAction -Execute "powershell.exe" -Argument $argString -WorkingDirectory (Split-Path -Parent $ScriptDir)
$trigger = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
$settings = New-ScheduledTaskSettingsSet `
    -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries `
    -StartWhenAvailable `
    -ExecutionTimeLimit (New-TimeSpan -Hours 0) `
    -MultipleInstances IgnoreNew

$principal = New-ScheduledTaskPrincipal -UserId $env:USERNAME -LogonType Interactive -RunLevel Limited

Register-ScheduledTask `
    -TaskName $TaskName `
    -Action $action `
    -Trigger $trigger `
    -Settings $settings `
    -Principal $principal `
    -Description "Tu dong chay ngam he thong AI Smart Home (Ollama, FastAPI 8000, Cloudflare Tunnel) khi dang nhap Windows." `
    -Force | Out-Null

Write-Host "[OK] Da dang ky tac vu Task Scheduler '$TaskName' thanh cong."
Write-Host "     He thong se tu dong khoi chay ngam moi khi ban dang nhap Windows."
Write-Host "     De go bo sau nay, chay: .\scripts\uninstall_autostart_windows.ps1"
