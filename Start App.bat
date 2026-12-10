@echo off
setlocal
title DataPilot AI
cd /d "%~dp0"

echo.
echo  DataPilot AI - starting with Docker
echo  --------------------------------------

where docker >nul 2>nul
if errorlevel 1 (
  echo  Docker Desktop is required: https://www.docker.com/products/docker-desktop/
  pause
  exit /b 1
)
docker info >nul 2>nul
if errorlevel 1 (
  echo  Docker is installed but not running. Start Docker Desktop, then run this file again.
  pause
  exit /b 1
)

if not exist ".env" (
  echo  Creating .env with random secrets...
  powershell -NoProfile -ExecutionPolicy Bypass -Command ^
    "$rng = [Security.Cryptography.RandomNumberGenerator]::Create();" ^
    "$hex = { $b = New-Object byte[] 32; $rng.GetBytes($b); ([BitConverter]::ToString($b) -replace '-','').ToLower() };" ^
    "Set-Content -Path .env -Encoding ascii -Value @(('JWT_SECRET_KEY=' + (& $hex)), ('POSTGRES_PASSWORD=' + (& $hex)), 'DP_PORT=8098')"
)

set "DP_PORT=8098"
for /f "tokens=1,2 delims==" %%A in ('findstr /b "DP_PORT=" .env') do set "DP_PORT=%%B"

echo  Building and starting containers (the first run takes a few minutes)...
docker compose up -d --build
if errorlevel 1 (
  echo  Docker Compose failed. See the messages above.
  pause
  exit /b 1
)

echo  Waiting for the app to become ready...
set /a tries=0
:wait
set /a tries+=1
powershell -NoProfile -Command "try { (Invoke-WebRequest -UseBasicParsing -TimeoutSec 3 http://127.0.0.1:%DP_PORT%/api/health/ready).StatusCode } catch { exit 1 }" >nul 2>nul
if not errorlevel 1 goto ready
if %tries% GEQ 90 (
  echo  The app did not become ready. Check: docker compose logs app
  pause
  exit /b 1
)
timeout /t 2 /nobreak >nul
goto wait

:ready
echo.
echo  DataPilot AI is running at http://localhost:%DP_PORT%
echo  Create an account, then try the sample data or upload a file.
echo  Stop it with:  docker compose down
start "" "http://localhost:%DP_PORT%"
pause
