@echo off
:: Run from this folder, whatever the current directory is
pushd "%~dp0"

:: The port the server really uses (PORT in .env.writer, else 5000): ask the app itself, so the browser and the server agree
set "PORT=5000"
for /f "delims=" %%p in ('.venv\Scripts\python.exe -c "from jwi.core import settings; print(settings.Settings('.').port())"') do set "PORT=%%p"

:: Launch browser after a 2-second delay to give the server time to start
start "" cmd /c "timeout /t 2 >nul && start http://127.0.0.1:%PORT%/"

:: Start the application (it listens on 127.0.0.1 only; close this window to stop it)
.venv\Scripts\python.exe app.py

pause
