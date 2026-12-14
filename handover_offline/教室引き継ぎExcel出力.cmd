@echo off
setlocal EnableExtensions DisableDelayedExpansion
set "LUMAI_EXPORT_PYTHON=%~dp0.venv\Scripts\python.exe"
if not exist "%LUMAI_EXPORT_PYTHON%" (
    echo The offline export environment is missing. See the handover manual in this folder.
    pause
    exit /b 1
)
"%LUMAI_EXPORT_PYTHON%" -E -s -B "%~dp0windows_launcher.py"
if errorlevel 1 (
    pause
    exit /b 1
)
exit /b 0
