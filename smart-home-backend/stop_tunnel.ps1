$BackendDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$PidFile    = Join-Path $BackendDir "tunnel.pid"
$stoppedAny = $false

if (Test-Path $PidFile) {
    $savedPid = (Get-Content -Path $PidFile -ErrorAction SilentlyContinue | Select-Object -First 1)
    if ($savedPid -match '^\d+$') {
        $p = Get-Process -Id ([int]$savedPid) -ErrorAction SilentlyContinue
        if ($p) {
            Stop-Process -Id $p.Id -Force -ErrorAction SilentlyContinue
            Write-Host "[OK] Đã dừng Cloudflare Tunnel (PID: $($p.Id))."
            $stoppedAny = $true
        }
    }
    Remove-Item -LiteralPath $PidFile -Force -ErrorAction SilentlyContinue
}

$remaining = Get-Process -Name "cloudflared" -ErrorAction SilentlyContinue
if ($remaining) {
    $remaining | Stop-Process -Force -ErrorAction SilentlyContinue
    Write-Host "[OK] Đã dừng toàn bộ tiến trình cloudflared đang chạy nền."
    $stoppedAny = $true
}

if (-not $stoppedAny) {
    Write-Host "[INFO] Không có tiến trình Cloudflare Tunnel nào đang chạy."
}
