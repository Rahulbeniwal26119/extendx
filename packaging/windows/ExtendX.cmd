@echo off
setlocal
cd /d "%~dp0..\.." || exit /b 1
set "host_python=build\windows\Scripts\python.exe"
if not exist "%host_python%" (
    py -3 -m venv build\windows
    if errorlevel 1 (
        echo Install 64-bit Python 3.12 with its Windows launcher and try again.
        goto failed
    )
)
"%host_python%" -c "import cryptography, imageio_ffmpeg" 2>nul
if errorlevel 1 (
    "%host_python%" -m pip install -r host\requirements-windows.txt
    if errorlevel 1 goto failed
)
rem No arguments: open the ExtendX window. Any argument keeps the console host,
rem so every documented flag still works the way it did.
rem pythonw.exe runs it without a console window of its own. The window adds ExtendX
rem to the Start menu the first time, so later it can be opened from there.
if "%~1"=="" (
    if exist "build\windows\Scripts\pythonw.exe" (
        start "" "build\windows\Scripts\pythonw.exe" "host\extendx_ui.py"
    ) else (
        start "" /min "%host_python%" "host\extendx_ui.py"
    )
    exit /b 0
)
"%host_python%" -u host\extendx_windows.py %*
if errorlevel 1 goto failed
exit /b 0

:failed
pause
exit /b 1
