@echo off
setlocal
chcp 65001 >nul
set "PYTHONUTF8=1"
where py.exe >nul 2>&1
if not errorlevel 1 (
    py -3 "%~dp0tests\can_only\run.py" %*
) else (
    python "%~dp0tests\can_only\run.py" %*
)
set "CAN_TEST_EXIT=%errorlevel%"
if "%~1"=="" pause
exit /b %CAN_TEST_EXIT%
