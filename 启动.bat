@echo off
setlocal

rem ==========================================================
rem  m3u8 - mp4 launcher
rem  Double-click : open the GUI
rem  Drag a file or folder onto this .bat : load and start
rem ==========================================================

set "HERE=%~dp0"
set "SCRIPT=%HERE%m3u8_to_mp4.pyw"

if not exist "%SCRIPT%" (
    echo [ERROR] m3u8_to_mp4.pyw not found in the same folder.
    pause
    exit /b 1
)

set "FLAG="
if not "%~1"=="" set "FLAG=--now"

where pyw >nul 2>nul
if not errorlevel 1 (
    start "" pyw -3 "%SCRIPT%" %* %FLAG%
    exit /b 0
)

where pythonw >nul 2>nul
if not errorlevel 1 (
    start "" pythonw "%SCRIPT%" %* %FLAG%
    exit /b 0
)

echo [ERROR] Python not found.
echo Install Python 3.9+ and tick "Add python.exe to PATH".
echo https://www.python.org/downloads/
pause
exit /b 1
