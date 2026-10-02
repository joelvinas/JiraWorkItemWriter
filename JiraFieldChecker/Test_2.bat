@echo off
setlocal
cd /d "%~dp0"
set PYTHONUTF8=1

echo Test 2: CREATE missing fields and contexts in Jira as the ADMIN bot (.env.admin).
echo Screen changes are not auto-approved; you will be asked about each one.
echo Check that the project key in config.json is your throwaway project.
echo Request log: jira_trace_test2.jsonl
echo.

choice /c YN /n /m "Continue? [Y/N] "
if errorlevel 2 (
    echo Cancelled. Nothing was changed.
    pause
    exit /b 0
)
echo.

".venv\Scripts\python.exe" check_jira_fields.py --env-file .env.admin --yes --trace jira_trace_test2.jsonl
set RC=%ERRORLEVEL%

echo.
echo Exit code: %RC%  (0 = all checks passed, 1 = something failed or is missing)
pause
exit /b %RC%
