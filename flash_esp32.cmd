@echo off
setlocal
chcp 65001 >nul
set PYTHONUTF8=1
where py.exe >nul 2>&1
if not errorlevel 1 (
    py -3 "%~dp0host\flash_esp32.py" %*
) else (
    python "%~dp0host\flash_esp32.py" %*
)
set "FLASH_EXIT=%errorlevel%"
if "%~1"=="" if not "%FLASH_EXIT%"=="0" pause
exit /b %FLASH_EXIT%
