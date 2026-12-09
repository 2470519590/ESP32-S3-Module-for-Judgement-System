@echo off
setlocal
chcp 65001 >nul
set "PYTHONUTF8=1"
where py.exe >nul 2>&1
if not errorlevel 1 (
    py -3 "%~dp0tests\fsk_receiver\capture_ota.py" %*
) else (
    python "%~dp0tests\fsk_receiver\capture_ota.py" %*
)
set "FSK_TEST_EXIT=%errorlevel%"
if "%~1"=="" if not "%FSK_TEST_EXIT%"=="0" pause
exit /b %FSK_TEST_EXIT%
