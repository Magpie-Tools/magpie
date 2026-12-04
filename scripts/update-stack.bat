@echo off
setlocal

set "SCRIPT_DIR=%~dp0"
set "INSTALL_DIR=%MAGLANE_INSTALL_DIR%"
if not defined INSTALL_DIR set "INSTALL_DIR=%MAGPIE_INSTALL_DIR%"
if not defined INSTALL_DIR set "INSTALL_DIR=%SCRIPT_DIR%\.."
pushd "%INSTALL_DIR%" || exit /b 1

if not exist ".env" (
  if "%PROXY_ENCRYPTION_KEY%"=="" (
    echo Missing .env ^(required for PROXY_ENCRYPTION_KEY^).
    echo Create it from .env.example ^(or set PROXY_ENCRYPTION_KEY^) and rerun.
    popd
    exit /b 1
  )
)

where docker >nul 2>&1
if errorlevel 1 (
  echo Docker is required but was not found. Install Docker Desktop.
  popd
  exit /b 1
)

docker compose version >nul 2>&1
if not errorlevel 1 (
  set "COMPOSE_EXE=docker"
  set "COMPOSE_ARGS=compose"
) else (
  where docker-compose >nul 2>&1
  if errorlevel 1 (
    echo Docker Compose is required but was not found. Install Docker Desktop or docker-compose.
    popd
    exit /b 1
  )
  set "COMPOSE_EXE=docker-compose"
  set "COMPOSE_ARGS="
)

set "LEGACY_ARGS="
if exist "docker-compose.yml" (
  findstr /r /c:"^[ ]*container_name:[ ]*magpie_backend" "docker-compose.yml" >nul
  if not errorlevel 1 set "LEGACY_ARGS=-LegacyDefaults"
)

set "STASHED=0"
echo Checking for local changes...
for /f "delims=" %%i in ('git status --porcelain') do (
  set "STASHED=1"
  goto doStash
)
:doStash
if "%STASHED%"=="1" (
  echo Local changes detected. Temporarily stashing...
  git stash push --include-untracked >nul
  if errorlevel 1 (
    echo Failed to stash local changes. Resolve them manually and rerun.
    popd
    exit /b 1
  )
)

echo Pulling latest changes...
git pull --ff-only
if errorlevel 1 (
  if "%STASHED%"=="1" (
    echo Restoring stashed changes after failed pull...
    git stash pop
    if errorlevel 1 (
      echo Automatic restore of stashed changes failed. Run "git stash pop" manually.
    )
  )
  popd
  exit /b %ERRORLEVEL%
)

if "%STASHED%"=="1" (
  echo Restoring local changes...
  git stash pop
  if errorlevel 1 (
    echo Automatic restore failed. Run "git stash pop" manually.
    popd
    exit /b 1
  )
)

rem Reuse the updater's Compose selection without downloading over the checkout.
set "MAGLANE_INSTALL_DIR=%CD%"
powershell -NoProfile -ExecutionPolicy Bypass -File "scripts\update.ps1" -LocalConfig %LEGACY_ARGS%
if errorlevel 1 (
  popd
  exit /b 1
)

echo Done. Frontend is available at http://localhost:5050 and backend API at http://localhost:5656/api
popd
exit /b 0
