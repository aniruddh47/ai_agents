@echo off
setlocal

cd /d "%~dp0"

powershell.exe -NoLogo -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\start-mantis.ps1" %*

if errorlevel 1 (
    echo.
    echo Mantis failed to start. Check the error above.
    pause
    exit /b 1
)

endlocal
