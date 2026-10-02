@echo off
setlocal
cd /d "%~dp0"

if not exist ".venv\Scripts\python.exe" (
    echo Creating virtual environment in .venv ...
    python -m venv .venv
    if errorlevel 1 (
        echo Could not create .venv. Is Python installed and on PATH?
        pause
        exit /b 1
    )
)

".venv\Scripts\python.exe" -m pip install -r requirements.txt
set RC=%ERRORLEVEL%

echo.
if %RC%==0 (
    echo Dependencies installed.
) else (
    echo pip failed with exit code %RC%.
)
pause
exit /b %RC%
