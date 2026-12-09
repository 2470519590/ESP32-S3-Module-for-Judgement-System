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
    set "OTA_UI_PYTHON=E:\miniconda\envs\py310\python.exe"
    goto configured
)
echo 缺少终端界面依赖。请先运行：py -3 -m pip install prompt-toolkit
pause
exit /b 1
:plain
where py.exe >nul 2>&1
if not errorlevel 1 (
    py -3 "%~dp0host\vehicle_diag.py" %*
) else (
    python "%~dp0host\vehicle_diag.py" %*
)
goto done
:configured
"%OTA_UI_PYTHON%" "%~dp0host\vehicle_diag.py"
goto done
:python_ui
python "%~dp0host\vehicle_diag.py"
goto done
:launcher_ui
py -3 "%~dp0host\vehicle_diag.py"
:done
set "DIAG_EXIT=%errorlevel%"
if "%~1"=="" if not "%DIAG_EXIT%"=="0" pause
exit /b %DIAG_EXIT%
