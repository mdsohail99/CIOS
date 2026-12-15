@echo off
chcp 65001 >NUL 2>&1
pushd "%~dp0"
title CIOS - Career Intelligence Operating System

echo.
echo  ==========================================
echo    CIOS  -  One-Click Local Launcher
echo  ==========================================
echo.

REM 1. Verify Python 3.12+
python --version >NUL 2>&1
if %errorlevel% neq 0 (
    echo  [ERROR] Python 3.12+ not found on PATH.
    pause & popd & exit /b 1
)
python -c "import sys; v=sys.version_info; exit(0 if (v[0]==3 and v[1]>=12) else 1)" >NUL 2>&1
if %errorlevel% neq 0 (
    echo  [ERROR] Python 3.12 or higher is required.
    pause & popd & exit /b 1
)

REM 2. Verify Node.js
node --version >NUL 2>&1
if %errorlevel% neq 0 (
    echo  [ERROR] Node.js 20+ not found on PATH.
    pause & popd & exit /b 1
)

REM 3. Ensure backend virtualenv & packages
if not exist "apps\api\.venv\Scripts\python.exe" (
    echo  [1/4] Creating Python virtual environment...
    python -m venv "apps\api\.venv"
    if errorlevel 1 (
        echo  [ERROR] Failed to create apps\api\.venv.
        pause & popd & exit /b 1
    )
) else (
    echo  [1/4] Python virtualenv:             OK
)

"apps\api\.venv\Scripts\python.exe" -c "import uvicorn, fastapi, cios_search, playwright" >NUL 2>&1
if %errorlevel% neq 0 (
    echo  [2/4] Installing backend and search dependencies...
    "apps\api\.venv\Scripts\python.exe" -m pip install --upgrade pip --quiet --disable-pip-version-check
    "apps\api\.venv\Scripts\python.exe" -m pip install -r "apps\api\requirements.txt" --quiet --disable-pip-version-check
    if errorlevel 1 (
        echo  [ERROR] pip install -r apps\api\requirements.txt failed.
        pause & popd & exit /b 1
    )
    "apps\api\.venv\Scripts\python.exe" -m pip install -e "services\search" --quiet --disable-pip-version-check
    if errorlevel 1 (
        echo  [ERROR] pip install -e services\search failed.
        pause & popd & exit /b 1
    )
    "apps\api\.venv\Scripts\python.exe" -m playwright install chromium --no-shell
    if errorlevel 1 (
        echo  [ERROR] playwright chromium install failed.
        pause & popd & exit /b 1
    )
) else (
    echo  [2/4] Backend dependencies:          OK
)

REM 4. Ensure apps\api\.env exists with real generated secrets
if not exist "apps\api\.env" (
    echo  [3/4] Generating apps\api\.env with local secrets...
    copy /Y ".env.example" "apps\api\.env" >NUL
    "apps\api\.venv\Scripts\python.exe" -c "import secrets, pathlib, subprocess, os; p = pathlib.Path(r'apps\api\.env'); text = p.read_text(encoding='utf-8'); text = '\n'.join([line for line in text.splitlines() if not line.startswith(('CIOS_INSTALL_TOKEN=', 'CIOS_JWT_SECRET='))]); text += f'\nCIOS_INSTALL_TOKEN={secrets.token_urlsafe(32)}\nCIOS_JWT_SECRET={secrets.token_urlsafe(32)}\n'; p.write_text(text, encoding='utf-8'); user = os.environ.get('USERNAME'); user and subprocess.run(['icacls', str(p), '/inheritance:r', '/grant:r', f'{user}:(R,W)'], capture_output=True)"
    if errorlevel 1 (
        echo  [ERROR] Failed to initialize apps\api\.env.
        pause & popd & exit /b 1
    )
) else (
    echo  [3/4] Backend .env config:           OK
)

REM 5. Run database migrations (skip if cios-api is already live to avoid SQLite lock contention)
"apps\api\.venv\Scripts\python.exe" -c "import sys; sys.path.insert(0, '.'); from scripts import start_servers; sys.exit(0 if start_servers._probe_cios_api() else 1)" >NUL 2>&1
if %errorlevel% neq 0 (
    pushd "apps\api"
    ".venv\Scripts\python.exe" -m alembic upgrade head >NUL
    if errorlevel 1 (
        popd
        echo  [ERROR] Database migration: alembic upgrade head failed.
        pause & popd & exit /b 1
    )
    popd
)

REM 6. Ensure frontend dependencies
if not exist "apps\web\node_modules\" (
    echo  [4/4] Installing frontend dependencies...
    pushd "apps\web"
    call npm ci --silent
    if errorlevel 1 (
        popd
        echo  [ERROR] npm ci failed in apps\web.
        pause & popd & exit /b 1
    )
    popd
) else (
    echo  [4/4] Frontend dependencies:         OK
)

echo.
"apps\api\.venv\Scripts\python.exe" "scripts\start_servers.py"
if %errorlevel% neq 0 (
    echo.
    echo  [ERROR] CIOS failed to start. See messages above.
    pause
)
popd
