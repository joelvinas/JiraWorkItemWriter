@echo off
setlocal
cd /d "%~dp0"
set PYTHONUTF8=1

:: Safe default when double-clicked: read-only check plus a request log.
:: Pass your own flags to override, e.g.  start.bat --yes
set ARGS=%*
if "%ARGS%"=="" set ARGS=--check-only --trace jira_trace.jsonl

".venv\Scripts\python.exe" check_jira_fields.py %ARGS%
set RC=%ERRORLEVEL%

echo.
echo Exit code: %RC%
pause
exit /b %RC%