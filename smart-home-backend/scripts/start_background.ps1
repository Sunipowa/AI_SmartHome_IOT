<#
.SYNOPSIS
    Khoi chay ngam toan bo he thong AI Smart Home tren Windows (Ollama + FastAPI + Cloudflare Tunnel).
.DESCRIPTION
    - Tu kiem tra va chi khoi dong dich vu nao chua chay.
    - Ghi log gon vao thu muc logs/ co tu dong xoay vong log (> 5 MB, giu toi da 5 ban sao).
    - Chay an hoan toan (WindowStyle Hidden), khong giu cua so terminal.
#>
param(
    [switch]$SkipTunnel,
    [int]$MaxLogSizeMB = 5,
    [int]$MaxLogBackups = 5
)

$ErrorActionPreference = "Stop"

$ScriptDir  = Split-Path -Parent $MyInvocation.MyCommand.Path
$BackendDir = Split-Path -Parent $ScriptDir
$LogsDir    = Join-Path $BackendDir "logs"
$PidDir     = Join-Path $LogsDir "pids"

New-Item -ItemType Directory -Path $LogsDir -Force | Out-Null
New-Item -ItemType Directory -Path $PidDir -Force | Out-Null

$MainLog = Join-Path $LogsDir "launcher.log"

function Rotate-LogFile {
    param(
        [string]$FilePath,
        [int]$MaxSizeMB = 5,
        [int]$MaxBackups = 5
    )
    if (-not (Test-Path -LiteralPath $FilePath)) { return }
    $fileInfo = Get-Item -LiteralPath $FilePath -ErrorAction SilentlyContinue
    if (-not $fileInfo) { return }
    $limitBytes = [int64]$MaxSizeMB * 1MB
    if ($fileInfo.Length -lt $limitBytes) { return }

    for ($i = $MaxBackups; $i -ge 1; $i--) {
        $src = if ($i -eq 1) { $FilePath } else { "$FilePath.$($i - 1)" }
        $dst = "$FilePath.$i"
        if (Test-Path -LiteralPath $src) {
            if ($i -eq $MaxBackups -and (Test-Path -LiteralPath $dst)) {
                Remove-Item -LiteralPath $dst -Force -ErrorAction SilentlyContinue
            }
            Move-Item -LiteralPath $src -Destination $dst -Force -ErrorAction SilentlyContinue
        }
    }
}

function Write-LauncherLog {
    param([string]$Message)
    Rotate-LogFile -FilePath $MainLog -MaxSizeMB $MaxLogSizeMB -MaxBackups $MaxLogBackups
    $ts = Get-Date -Format "yyyy-MM-dd HH:mm:ss"
    $line = "[$ts] $Message"
    Add-Content -Path $MainLog -Value $line -Encoding UTF8
    Write-Output $line
}

function Test-HttpAlive {
    param([string]$Url, [int]$TimeoutSec = 3)
    try {
        $resp = Invoke-WebRequest -Uri $Url -UseBasicParsing -TimeoutSec $TimeoutSec -ErrorAction Stop
        return ($resp.StatusCode -ge 200 -and $resp.StatusCode -lt 400)
    } catch {
        return $false
    }
}

Write-LauncherLog "=== Bat dau kiem tra & khoi chay ngam AI Smart Home ==="

# ------------------------------------------------------------------------------
# 1. Kiem tra & khoi chay Ollama (neu chua chay)
# ------------------------------------------------------------------------------
if (Test-HttpAlive -Url "http://127.0.0.1:11434/api/version") {
    Write-LauncherLog "[OK] Ollama da dang chay tai http://127.0.0.1:11434."
} else {
    $ollamaCmd = Get-Command ollama -ErrorAction SilentlyContinue
    if ($ollamaCmd) {
        $ollamaOut = Join-Path $LogsDir "ollama.out.log"
        $ollamaErr = Join-Path $LogsDir "ollama.err.log"
        Rotate-LogFile -FilePath $ollamaOut -MaxSizeMB $MaxLogSizeMB -MaxBackups $MaxLogBackups
        Rotate-LogFile -FilePath $ollamaErr -MaxSizeMB $MaxLogSizeMB -MaxBackups $MaxLogBackups

        $pOllama = Start-Process -FilePath $ollamaCmd.Source `
            -ArgumentList @("serve") `
            -WorkingDirectory $BackendDir `
            -RedirectStandardOutput $ollamaOut `
            -RedirectStandardError $ollamaErr `
            -WindowStyle Hidden `
            -PassThru
        Set-Content -Path (Join-Path $PidDir "ollama.pid") -Value $pOllama.Id -Encoding ASCII
        Write-LauncherLog "[START] Da khoi chay ngam Ollama (PID: $($pOllama.Id))."
        Start-Sleep -Seconds 3
    } else {
        Write-LauncherLog "[WARN] Khong tim thay lenh 'ollama' trong PATH; bo qua khoi dong Ollama."
    }
}

# ------------------------------------------------------------------------------
# 2. Kiem tra & khoi chay FastAPI uvicorn (host 0.0.0.0, port 8000)
# ------------------------------------------------------------------------------
if (Test-HttpAlive -Url "http://127.0.0.1:8000/health") {
    Write-LauncherLog "[OK] FastAPI Backend da dang chay tai http://0.0.0.0:8000."
} else {
    $uvicornExe = Join-Path $BackendDir ".venv\Scripts\uvicorn.exe"
    if (-not (Test-Path -LiteralPath $uvicornExe)) {
        $uCmd = Get-Command uvicorn -ErrorAction SilentlyContinue
        if ($uCmd) { $uvicornExe = $uCmd.Source }
    }

    if (Test-Path -LiteralPath $uvicornExe) {
        $apiOut = Join-Path $LogsDir "fastapi.out.log"
        $apiErr = Join-Path $LogsDir "fastapi.err.log"
        Rotate-LogFile -FilePath $apiOut -MaxSizeMB $MaxLogSizeMB -MaxBackups $MaxLogBackups
        Rotate-LogFile -FilePath $apiErr -MaxSizeMB $MaxLogSizeMB -MaxBackups $MaxLogBackups

        $pApi = Start-Process -FilePath $uvicornExe `
            -ArgumentList @("main:app", "--app-dir", $BackendDir, "--host", "0.0.0.0", "--port", "8000") `
            -WorkingDirectory $BackendDir `
            -RedirectStandardOutput $apiOut `
            -RedirectStandardError $apiErr `
            -WindowStyle Hidden `
            -PassThru
        Set-Content -Path (Join-Path $PidDir "fastapi.pid") -Value $pApi.Id -Encoding ASCII
        Write-LauncherLog "[START] Da khoi chay ngam FastAPI uvicorn (PID: $($pApi.Id))."

        $apiReady = $false
        for ($i = 0; $i -lt 15; $i++) {
            Start-Sleep -Seconds 1
            if (Test-HttpAlive -Url "http://127.0.0.1:8000/health") {
                $apiReady = $true
                break
            }
        }
        if ($apiReady) {
            Write-LauncherLog "[OK] FastAPI da san sang tai http://localhost:8000/app/."
        } else {
            Write-LauncherLog "[WARN] FastAPI chua phan hoi /health sau 15 giay. Kiem tra $apiErr."
        }
    } else {
        Write-LauncherLog "[ERROR] Khong tim thay uvicorn (.venv\Scripts\uvicorn.exe)."
        exit 1
    }
}

# ------------------------------------------------------------------------------
# 3. Kiem tra & khoi chay Cloudflare Tunnel (neu khong truyen -SkipTunnel)
# ------------------------------------------------------------------------------
if ($SkipTunnel) {
    Write-LauncherLog "[INFO] Bo qua Cloudflare Tunnel theo tuy chon -SkipTunnel."
    exit 0
}

$runningTunnel = Get-Process -Name "cloudflared" -ErrorAction SilentlyContinue
if ($runningTunnel) {
    Write-LauncherLog "[OK] Cloudflare Tunnel da dang chay (PID: $($runningTunnel[0].Id))."
} else {
    $localBin = Join-Path $BackendDir "bin\cloudflared.exe"
    $cfExe = $null
    if (Test-Path -LiteralPath $localBin) {
        $cfExe = $localBin
    } else {
        $cfCmd = Get-Command cloudflared -ErrorAction SilentlyContinue
        if ($cfCmd) { $cfExe = $cfCmd.Source }
    }

    if ($cfExe) {
        $cfOut = Join-Path $LogsDir "tunnel.out.log"
        $cfErr = Join-Path $LogsDir "tunnel.err.log"
        Rotate-LogFile -FilePath $cfOut -MaxSizeMB $MaxLogSizeMB -MaxBackups $MaxLogBackups
        Rotate-LogFile -FilePath $cfErr -MaxSizeMB $MaxLogSizeMB -MaxBackups $MaxLogBackups

        $pCf = Start-Process -FilePath $cfExe `
            -ArgumentList @("tunnel", "--url", "http://localhost:8000", "--no-autoupdate") `
            -WorkingDirectory $BackendDir `
            -RedirectStandardOutput $cfOut `
            -RedirectStandardError $cfErr `
            -WindowStyle Hidden `
            -PassThru
        Set-Content -Path (Join-Path $PidDir "cloudflared.pid") -Value $pCf.Id -Encoding ASCII
        Write-LauncherLog "[START] Da khoi chay ngam Cloudflare Tunnel (PID: $($pCf.Id))."

        $publicUrl = $null
        for ($i = 0; $i -lt 15; $i++) {
            Start-Sleep -Seconds 1
            if (Test-Path -LiteralPath $cfErr) {
                $raw = Get-Content -Path $cfErr -Raw -ErrorAction SilentlyContinue
                if ($raw -match "https://[a-zA-Z0-9-]+\.trycloudflare\.com") {
                    $publicUrl = $Matches[0]
                    break
                }
            }
        }
        if ($publicUrl) {
            Set-Content -Path (Join-Path $LogsDir "public_url.txt") -Value $publicUrl -Encoding UTF8
            Write-LauncherLog "[OK] Cloudflare HTTPS URL: $publicUrl/app/"
        } else {
            Write-LauncherLog "[WARN] Chua trich xuat duoc URL tunnel sau 15 giay. Xem log: $cfErr"
        }
    } else {
        Write-LauncherLog "[WARN] Khong tim thay cloudflared. Bo qua khoi dong tunnel."
    }
}

Write-LauncherLog "=== Hoan tat khoi chay ngam AI Smart Home ==="
