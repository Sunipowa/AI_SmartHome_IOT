$ErrorActionPreference = "Stop"

$BackendDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$LocalBin   = Join-Path $BackendDir "bin\cloudflared.exe"
$LogFile    = Join-Path $BackendDir "tunnel.log"
$OutFile    = Join-Path $BackendDir "tunnel.out.log"
$PidFile    = Join-Path $BackendDir "tunnel.pid"

# 1. Tìm file thực thi cloudflared (ưu tiên bản cục bộ trong bin\cloudflared.exe)
if (Test-Path $LocalBin) {
    $CloudflaredExe = $LocalBin
} elseif (Get-Command cloudflared -ErrorAction SilentlyContinue) {
    $CloudflaredExe = (Get-Command cloudflared).Source
} else {
    Write-Error "Không tìm thấy cloudflared. Hãy cài đặt hoặc đặt file vào $LocalBin."
    exit 1
}

# 2. Dừng tiến trình cloudflared cũ nếu đang chạy để tránh khóa file log
$existing = Get-Process -Name "cloudflared" -ErrorAction SilentlyContinue
if ($existing) {
    $existing | Stop-Process -Force -ErrorAction SilentlyContinue
    Start-Sleep -Seconds 1
}

Remove-Item -LiteralPath $LogFile -Force -ErrorAction SilentlyContinue
Remove-Item -LiteralPath $OutFile -Force -ErrorAction SilentlyContinue
Remove-Item -LiteralPath $PidFile -Force -ErrorAction SilentlyContinue

# 3. Khởi chạy Cloudflare Quick Tunnel chạy nền tách biệt (detached, không treo terminal)
$argsList = @("tunnel", "--url", "http://localhost:8000", "--no-autoupdate")
$proc = Start-Process -FilePath $CloudflaredExe `
    -ArgumentList $argsList `
    -WorkingDirectory $BackendDir `
    -RedirectStandardError $LogFile `
    -RedirectStandardOutput $OutFile `
    -WindowStyle Hidden `
    -PassThru

Set-Content -Path $PidFile -Value $proc.Id -Encoding ASCII
Write-Host "[OK] Đã khởi chạy Cloudflare Quick Tunnel chạy nền (PID: $($proc.Id))."
Write-Host "[..] Đang chờ lấy đường dẫn công khai từ $LogFile..."

# 4. Đợi 5-15 giây để đọc đường dẫn https://*.trycloudflare.com
$publicUrl = $null
for ($i = 0; $i -lt 20; $i++) {
    Start-Sleep -Seconds 1
    if (Test-Path $LogFile) {
        $content = Get-Content -Path $LogFile -Raw -ErrorAction SilentlyContinue
        if ($content -match "https://[a-zA-Z0-9-]+\.trycloudflare\.com") {
            $publicUrl = $Matches[0]
            break
        }
    }
}

if ($publicUrl) {
    Write-Host ""
    Write-Host "============================================================"
    Write-Host "  CLOUDFLARE QUICK TUNNEL DA SAN SANG (HTTPS)"
    Write-Host "============================================================"
    Write-Host "  - Web HTML Quan gia : $publicUrl/app/"
    Write-Host "  - Base URL (API/Zalo): $publicUrl"
    Write-Host "  - Log file          : $LogFile"
    Write-Host "  - Dung tunnel       : .\stop_tunnel.ps1"
    Write-Host "============================================================"
} else {
    Write-Warning "Chưa thấy URL trycloudflare.com sau 20 giây. Kiểm tra log tại: $LogFile"
}
