@echo off
setlocal

:: 1. Create virtual environment if it doesn't exist yet
if not exist ".venv" (
    echo Creating virtual environment...
    python -m venv .venv
)

:: 2. Copy .env.example to .env if .env doesn't exist yet
if not exist ".env" (
    if exist ".env.example" (
        echo Creating .env from .env.example...
        copy .env.example .env
        echo PLEASE NOTE: Remember to open .env and fill in your environment variables!
    )
)

:: 3. Run using python/pip directly inside the venv
echo Installing dependencies...
call .venv\Scripts\python.exe -m pip install -r requirements.txt

echo Starting application...
call .venv\Scripts\python.exe app.py

pause