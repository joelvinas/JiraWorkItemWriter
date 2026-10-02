@echo off

:: Launch browser after a 2-second delay to give the server time to start
start "" cmd /c "timeout /t 2 >nul && start http://127.0.0.1:5000/"

:: Start the application
.venv\Scripts\python.exe app.py

pause