@echo off
setlocal EnableExtensions

echo ============================================
echo   Building MaidPC Standalone Executable
echo ============================================

cd /d "%~dp0"

REM Pick Python 3.12+ (prefers venv if present, then py launcher, then python on PATH)
set "PY_CMD="
if exist ".venv\Scripts\python.exe" (
    set "PY_CMD=.venv\Scripts\python.exe"
) else (
    py -3.12 --version >nul 2>&1
    if not errorlevel 1 (
        set "PY_CMD=py -3.12"
    ) else (
        py -3 --version >nul 2>&1
        if not errorlevel 1 (
            set "PY_CMD=py -3"
        ) else (
            python --version >nul 2>&1
            if not errorlevel 1 (
                set "PY_CMD=python"
            )
        )
    )
)

if "%PY_CMD%"=="" (
    echo [ERROR] Python 3.12+ was not found. Install Python and try again.
    exit /b 1
)

echo Using Python: %PY_CMD%
%PY_CMD% --version

echo.
echo Installing / verifying dependencies from requirements.txt...
%PY_CMD% -m pip install --upgrade pip
%PY_CMD% -m pip install -r requirements.txt
if errorlevel 1 (
    echo [ERROR] Failed to install dependencies.
    exit /b 1
)

echo.
echo Running PyInstaller...
%PY_CMD% -m PyInstaller --noconfirm --clean --onefile --noconsole --name "MaidPC" --collect-all customtkinter app.py
if errorlevel 1 (
    echo [ERROR] PyInstaller build failed.
    exit /b 1
)

echo.
echo ============================================
echo   Build complete!
echo   Output: %~dp0dist\MaidPC.exe
echo ============================================
endlocal
