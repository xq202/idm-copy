@echo off
cd /d "%~dp0"
if "%~1"=="" (
    if exist ".venv\Scripts\pythonw.exe" (
        start "" ".venv\Scripts\pythonw.exe" -m idm
    ) else (
        start "" pythonw.exe -m idm
    )
    exit /b 0
)
if exist ".venv\Scripts\python.exe" (
    ".venv\Scripts\python.exe" -m idm %*
) else (
    python -m idm %*
)
