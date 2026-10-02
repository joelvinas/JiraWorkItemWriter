@echo off
setlocal
cd /d "%~dp0"
set PYTHONUTF8=1

echo Test 3: read-only verification as the WRITER bot (.env.writer). Nothing is changed.
echo This answers the real question: can the writer create issues with these fields?
echo Refused calls for admin-only endpoints (contexts, screens) are expected here;
echo what matters is "create-ready: yes" on every field and exit code 0.
echo Request log: jira_trace_test3.jsonl   Report: field_ids.writer.report.json
echo.

".venv\Scripts\python.exe" check_jira_fields.py --env-file .env.writer --check-only --output field_ids.writer.json --trace jira_trace_test3.jsonl
set RC=%ERRORLEVEL%

echo.
echo Exit code: %RC%  (0 = the writer can create all configured fields, 1 = it cannot)
pause
exit /b %RC%
