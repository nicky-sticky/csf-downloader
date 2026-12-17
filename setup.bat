@echo off
setlocal
cd /d "%~dp0"

set "CONFIG_ONLY="
set "DEV="
for %%a in (%*) do (
    if /i "%%~a"=="--config" set "CONFIG_ONLY=1"
    if /i "%%~a"=="--dev" set "DEV=1"
)

if defined CONFIG_ONLY goto :copy_configs

echo Checking Python...
if not defined PYTHON if exist .python-path set /p PYTHON=<.python-path
if not defined PYTHON set "PYTHON=python"
"%PYTHON%" --version >nul 2>&1
if %errorlevel% neq 0 (
    echo [ERROR] Python not found ^(set PYTHON or add it to PATH^).
    exit /b 1
)
"%PYTHON%" -c "import sys; raise SystemExit(0 if (3, 11) <= sys.version_info[:2] <= (3, 13) else 1)" >nul 2>&1
if %errorlevel% neq 0 (
    echo [ERROR] Python 3.11-3.13 is required.
    exit /b 1
)

echo Creating virtual environment...
if not exist "env\Scripts\python.exe" (
    "%PYTHON%" -m venv env
    if %errorlevel% neq 0 (
        echo [ERROR] Failed to create the virtual environment.
        exit /b 1
    )
)

echo Installing dependencies...
if defined DEV (
    env\Scripts\pip.exe install -r requirements-dev.txt
) else (
    env\Scripts\pip.exe install -r requirements.txt
)
if %errorlevel% neq 0 (
    echo [ERROR] Failed to install dependencies.
    exit /b 1
)

echo Registering package in editable mode...
env\Scripts\pip.exe install -e .
if %errorlevel% neq 0 (
    echo [ERROR] Failed to register package.
    exit /b 1
)

:copy_configs
echo Copying configuration templates...
if not exist ".env" (
    if exist ".env.dist" (
        copy ".env.dist" ".env" >nul
        echo [+] Created .env from template.
    )
)
if not exist ".env.prod" (
    if exist ".env.prod.dist" (
        copy ".env.prod.dist" ".env.prod" >nul
        echo [+] Created .env.prod from template.
    )
)
if not exist "config.toml" (
    if exist "config.toml.dist" (
        copy "config.toml.dist" "config.toml" >nul
        echo [+] Created config.toml from template.
    )
)
if not exist "creds.json" (
    if exist "creds.dist.json" (
        copy "creds.dist.json" "creds.json" >nul
        echo [+] Created creds.json from template.
    )
)
if not exist "excludes.json" (
    if exist "excludes.dist.json" (
        copy "excludes.dist.json" "excludes.json" >nul
        echo [+] Created excludes.json from template.
    )
)
if not exist "schedule.json" (
    if exist "schedule.dist.json" (
        copy "schedule.dist.json" "schedule.json" >nul
        echo [+] Created schedule.json from template.
    )
)

echo.
echo [OK] Setup complete.
echo Next: review the generated config files, then launch with run.bat (see README).
endlocal
