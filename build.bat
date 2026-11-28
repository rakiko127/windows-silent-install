@echo off
setlocal EnableDelayedExpansion
cd /d "%~dp0"

py -3 -m pip install -r requirements-build.txt
if errorlevel 1 exit /b %errorlevel%

py -3 -m PyInstaller --clean --noconfirm --onefile --windowed --uac-admin --name WindowsSilentInstall --distpath dist-staging --workpath build-staging main.py
if errorlevel 1 exit /b %errorlevel%

if not exist dist mkdir dist
copy /Y software-manifest.json dist-staging\software-manifest.json >nul
if errorlevel 1 exit /b %errorlevel%

copy /Y dist-staging\software-manifest.json dist\software-manifest.json >nul
if errorlevel 1 exit /b %errorlevel%
copy /Y dist-staging\WindowsSilentInstall.exe dist\WindowsSilentInstall.exe >nul
if errorlevel 1 goto publish_alternate
echo.
echo Build complete: dist\WindowsSilentInstall.exe
echo Keep software-manifest.json and the offline folder beside the EXE.
goto publish_complete

:publish_alternate
for /f %%i in ('powershell -NoProfile -Command "Get-Date -Format yyyyMMdd-HHmmss"') do set "BUILD_SUFFIX=%%i"
set "ALTERNATE_EXE=dist\WindowsSilentInstall-Updated-!BUILD_SUFFIX!.exe"
copy /Y dist-staging\WindowsSilentInstall.exe "!ALTERNATE_EXE!" >nul
if errorlevel 1 exit /b 1
echo.
echo An existing EXE is in use. Built: !ALTERNATE_EXE!
echo Keep software-manifest.json and the offline folder beside that EXE.

:publish_complete
rmdir /S /Q build-staging
rmdir /S /Q dist-staging
endlocal
