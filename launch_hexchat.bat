@echo off
setlocal

rem Usage: launch_hexchat.bat [python38_dir] [hexchat_exe]
rem Defaults:
rem   python38_dir = %APPDATA%\uv\python\cpython-3.8-windows-x86_64-none
rem   hexchat_exe  = %ProgramFiles%\HexChat\hexchat.exe

set "PY38=%~1"
if "%PY38%"=="" set "PY38=%APPDATA%\uv\python\cpython-3.8-windows-x86_64-none"

set "HEXCHAT_EXE=%~2"
if "%HEXCHAT_EXE%"=="" set "HEXCHAT_EXE=%ProgramFiles%\HexChat\hexchat.exe"

if not exist "%PY38%\python38.dll" (
    echo Error: python38.dll not found in "%PY38%"
    echo Usage: %~nx0 [python38_dir] [hexchat_exe]
    echo Tip: Install Python 3.8 with "uv python install 3.8"
    exit /b 1
)

if not exist "%HEXCHAT_EXE%" (
    echo Error: HexChat executable not found at "%HEXCHAT_EXE%"
    echo Usage: %~nx0 [python38_dir] [hexchat_exe]
    exit /b 1
)

set "PATH=%PY38%;%PATH%"
set "PYTHONHOME=%PY38%"
start "" "%HEXCHAT_EXE%"
