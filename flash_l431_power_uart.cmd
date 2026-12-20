@echo off
setlocal
title L431 Power Module - UART Firmware Flash
set "L431_DIR=%~dp0..\L431PM"
set "L431_HEX=build\L431PM.hex"
set "L431_SCRIPT=jlink_flash.jlink"
if not defined L431_CUBECLT set "L431_CUBECLT=E:/ST/STM32CubeCLT_1.23.0"
if not defined L431_JLINK_EXE set "L431_JLINK_EXE=%ProgramFiles%\JLink_V960\JLink.exe"

pushd "%L431_DIR%" || goto missing_project
set "L431_RC=1"
echo [L431 Power Module - UART Firmware]
echo Image: %CD%\%L431_HEX%
echo Target: STM32L431RC, SWD, 4000 kHz
if not exist "%L431_SCRIPT%" (
    echo ERROR: Missing L431 J-Link script: %L431_SCRIPT%
    goto done
)
if not exist "%L431_JLINK_EXE%" (
    echo ERROR: J-Link not found. Set L431_JLINK_EXE to the full path of JLink.exe.
    goto done
)
echo Building L431 from current sources...
"%L431_CUBECLT%/Make/bin/make.exe" -B -s -j4 "GCC_PATH=%L431_CUBECLT%/GNU-tools-for-STM32/bin" all
if errorlevel 1 (
    echo ERROR: Build failed. Flashing was not started.
    goto done
)
if not exist "%L431_HEX%" (
    echo ERROR: Build did not produce %L431_HEX%.
    goto done
)
if /i "%~1"=="--check" (
    echo L431 fresh build and paths OK. No probe connection made.
    set "L431_RC=0"
    goto done
)
set /a L431_ROUND=0

:next_board
if /i "%~1"=="--once" goto flash_board
echo.
echo Connect and power the next L431 before starting.
choice /c 1Q /n /m "[1] Flash L431  [Q] Quit: "
if errorlevel 2 goto done

:flash_board
set /a L431_ROUND+=1
echo.
echo ===== L431 Power UART - board %L431_ROUND% =====
"%L431_JLINK_EXE%" -device STM32L431RC -if SWD -speed 4000 -autoconnect 1 -ExitOnError 1 -CommanderScript "%L431_SCRIPT%"
set "L431_RC=%errorlevel%"
if "%L431_RC%"=="0" (echo L431 flash and verify succeeded.) else (echo L431 flash failed, exit code %L431_RC%.)
if /i not "%~1"=="--once" goto next_board

:done
popd
exit /b %L431_RC%

:missing_project
echo ERROR: Expected the L431PM project next to the ESP32 project.
if "%~1"=="" pause
exit /b 1
