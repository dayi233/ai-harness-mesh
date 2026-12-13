@echo off
setlocal
set "PYTHONUTF8=1"
set "PYTHONDONTWRITEBYTECODE=1"
set "BRIDGE_DIR=%~dp0"

for /f "delims=" %%D in ('dir /b /ad /o-n "%LOCALAPPDATA%\Programs\Python\Python3*" 2^>nul') do (
    if exist "%LOCALAPPDATA%\Programs\Python\%%D\pythonw.exe" (
        start "" "%LOCALAPPDATA%\Programs\Python\%%D\pythonw.exe" -B "%BRIDGE_DIR%AI-Harness-Mesh.pyw" %*
        exit /b 0
    )
)

where pyw >nul 2>nul
if "%ERRORLEVEL%"=="0" (
    start "" pyw -3 -B "%BRIDGE_DIR%AI-Harness-Mesh.pyw" %*
    exit /b 0
)

if exist "%BRIDGE_DIR%AI-Harness-Mesh.exe" (
    start "" "%BRIDGE_DIR%AI-Harness-Mesh.exe" %*
    exit /b 0
)

if exist "%BRIDGE_DIR%dist\AI-Harness-Mesh.exe" (
    start "" "%BRIDGE_DIR%dist\AI-Harness-Mesh.exe" %*
    exit /b 0
)

start "" pythonw -B "%BRIDGE_DIR%AI-Harness-Mesh.pyw" %*
exit /b 0
