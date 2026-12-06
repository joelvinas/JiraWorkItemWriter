@echo off
setlocal
cd /d "%~dp0"

:: 1. Create virtual environment if it doesn't exist yet
if not exist ".venv" (
    echo Creating virtual environment...
    python -m venv .venv
)

:: 2. Create the local settings files from their examples if they don't exist yet
if not exist ".env.writer" (
    if exist ".env.example" (
        echo Creating .env.writer from .env.example...
        copy .env.example .env.writer
        echo PLEASE NOTE: Open .env.writer and fill in the writer service account's email, API token and cloud ID.
        echo See docs\support\SETUP-service-accounts.md for how to create them.
    )
)
if not exist "config.json" (
    if exist "config.example.json" (
        echo Creating config.json from config.example.json...
        copy config.example.json config.json
        echo PLEASE NOTE: Open config.json and replace YOURPROJECTKEY with your Jira project key.
    )
)

:: 3. Run using python/pip directly inside the venv
echo Installing dependencies...
call .venv\Scripts\python.exe -m pip install -r requirements.txt

echo Starting application...
call .venv\Scripts\python.exe app.py

pause
