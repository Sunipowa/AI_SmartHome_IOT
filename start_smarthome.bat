@echo off
chcp 65001 >nul
title AI Smart Home - Launcher

set "ROOT_DIR=%~dp0"
set "BACKEND_DIR=%ROOT_DIR%smart-home-backend"
set "VENV_UVICORN=%BACKEND_DIR%\.venv\Scripts\uvicorn.exe"
set "OLLAMA_EXE=D:\Ollama\ollama.exe"
set "OLLAMA_MODELS=D:\Ollama\models"

echo ============================================================
echo   AI SMART HOME - KHOI DONG OLLAMA + FASTAPI BACKEND
echo ============================================================
echo.

:: 1. Kiem tra & bat Ollama server neu chua chay
curl.exe -fsS http://localhost:11434/api/version >nul 2>&1
if %errorlevel% equ 0 (
    echo [OK] Ollama server dang chay tai http://localhost:11434
) else (
    echo [..] Dang khoi dong Ollama server ^(OLLAMA_MODELS=%OLLAMA_MODELS%^)...
    if exist "%OLLAMA_EXE%" (
        start "Ollama AI Server" /min "%OLLAMA_EXE%" serve
    ) else (
        start "Ollama AI Server" /min ollama serve
    )
    timeout /t 4 /nobreak >nul
)

:: 2. Chon trang mo tu dong (/app/ neu da co index.html, nguoc lai /docs)
if exist "%BACKEND_DIR%\frontend-web\index.html" (
    set "OPEN_URL=http://localhost:8000/app/"
) else (
    set "OPEN_URL=http://localhost:8000/docs"
)

:: 3. In dia chi truy cap mang LAN (Wi-Fi)
echo.
echo [INFO] Dia chi truy cap:
echo   - Local : %OPEN_URL%
echo   - Docs  : http://localhost:8000/docs
for /f "tokens=2 delims=:" %%a in ('ipconfig ^| findstr /R /C:"IPv4 Address"') do (
    for /f "tokens=* delims= " %%b in ("%%a") do (
        echo   - LAN   : http://%%b:8000/docs
    )
)
echo.

:: 4. Kiem tra neu FastAPI da chay tren cong 8000 thi mo trinh duyet luon
curl.exe -fsS http://localhost:8000/health >nul 2>&1
if %errorlevel% equ 0 (
    echo [OK] FastAPI Backend dang chay san tai http://localhost:8000
    start "" "%OPEN_URL%"
    echo.
    echo Nhan phim bat ky de dong cua so nay...
    pause >nul
    exit /b 0
)

:: 5. Kiem tra venv & chay FastAPI Backend (Uvicorn)
if not exist "%VENV_UVICORN%" (
    echo [LOI] Khong tim thay "%VENV_UVICORN%".
    echo Hay kiem tra lai thu muc smart-home-backend\.venv
    pause
    exit /b 1
)

echo [..] Dang khoi dong FastAPI Backend tai http://0.0.0.0:8000 ...
echo [..] Trinh duyet se tu dong mo: %OPEN_URL%
echo [..] Giu cua so nay mo khi su dung. Nhan Ctrl+C de dung server.
echo.

:: Mo trinh duyet sau 3 giay khi Uvicorn khoi dong xong
start "" /min powershell -NoProfile -Command "Start-Sleep -Seconds 3; Start-Process '%OPEN_URL%'"

cd /d "%BACKEND_DIR%"
"%VENV_UVICORN%" main:app --host 0.0.0.0 --port 8000
pause
