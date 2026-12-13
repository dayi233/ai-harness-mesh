@echo off
setlocal
set "PYTHONUTF8=1"
set "PYTHONDONTWRITEBYTECODE=1"
set "MESH_SCRIPT=%~dp0bridge_cli.py"

if defined AI_BRIDGE_PYTHON if exist "%AI_BRIDGE_PYTHON%" goto run
if defined VIRTUAL_ENV if exist "%VIRTUAL_ENV%\Scripts\python.exe" (
    set "AI_BRIDGE_PYTHON=%VIRTUAL_ENV%\Scripts\python.exe"
    goto run
)
for /f "delims=" %%D in ('dir /b /ad /o-n "%LOCALAPPDATA%\Programs\Python\Python3*" 2^>nul') do (
    if exist "%LOCALAPPDATA%\Programs\Python\%%D\python.exe" (
        set "AI_BRIDGE_PYTHON=%LOCALAPPDATA%\Programs\Python\%%D\python.exe"
        goto run
    )
)
where py >nul 2>nul
if not errorlevel 1 goto launcher
set "AI_BRIDGE_PYTHON=python"

:run
"%AI_BRIDGE_PYTHON%" -X utf8 "%MESH_SCRIPT%" %*
endlocal & exit /b %ERRORLEVEL%

:launcher
py -3 -X utf8 "%MESH_SCRIPT%" %*
endlocal & exit /b %ERRORLEVEL%
