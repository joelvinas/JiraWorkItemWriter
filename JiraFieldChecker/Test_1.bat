@echo off
setlocal
cd /d "%~dp0"
set PYTHONUTF8=1

echo Test 1: read-only check as the ADMIN bot (.env.admin). Nothing in Jira is changed.
echo Request log: jira_trace_test1.jsonl
echo.

".venv\Scripts\python.exe" check_jira_fields.py --env-file .env.admin --check-only --trace jira_trace_test1.jsonl
set RC=%ERRORLEVEL%

echo.
echo Exit code: %RC%  (0 = all checks passed, 1 = something failed or is missing)
pause
exit /b %RC%
