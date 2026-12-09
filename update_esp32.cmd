@echo off
setlocal
chcp 65001 >nul
set "PYTHONUTF8=1"
if not "%~1"=="" goto plain
if defined OTA_UI_PYTHON goto configured
python -c "import prompt_toolkit" >nul 2>&1
if not errorlevel 1 goto python_ui
py -3 -c "import prompt_toolkit" >nul 2>&1
if not errorlevel 1 goto launcher_ui
if exist "E:\miniconda\envs\py310\python.exe" (
    "E:\miniconda\envs\py310\python.exe" -c "import prompt_toolkit" >nul 2>&1
    if not errorlevel 1 (
        set "OTA_UI_PYTHON=E:\miniconda\envs\py310\python.exe"
        goto configured
    )
)
:plain
where py.exe >nul 2>&1
if not errorlevel 1 (
    py -3 "%~dp0host\ota_lan.py" %*
) else (
    python "%~dp0host\ota_lan.py" %*
)
goto done
:configured
"%OTA_UI_PYTHON%" "%~dp0host\ota_lan.py"
goto done
:python_ui
python "%~dp0host\ota_lan.py"
goto done
:launcher_ui
py -3 "%~dp0host\ota_lan.py"
:done
set "OTA_EXIT=%errorlevel%"
if "%~1"=="" if not "%OTA_EXIT%"=="0" pause
exit /b %OTA_EXIT%
