@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0.."

echo [1/3] Building slimmed onedir app via packaging\kanpan.spec...
".venv\Scripts\pyinstaller.exe" --noconfirm --clean packaging\kanpan.spec
if not %errorlevel%==0 (
    echo Build failed!
    pause
    exit /b 1
)

echo [2/3] Creating portable zip package at project root...
if exist "看盘小助手-绿色免安装版.zip" del /F /Q "看盘小助手-绿色免安装版.zip"
powershell -NoProfile -Command "$ProgressPreference='SilentlyContinue'; Compress-Archive -Path 'dist\看盘小助手' -DestinationPath '看盘小助手-绿色免安装版.zip' -Force"

echo [3/3] Checking Inno Setup compiler (ISCC.exe)...
set "ISCC="
if exist "C:\Program Files (x86)\Inno Setup 6\ISCC.exe" set "ISCC=C:\Program Files (x86)\Inno Setup 6\ISCC.exe"
if not defined ISCC if exist "C:\Program Files\Inno Setup 6\ISCC.exe" set "ISCC=C:\Program Files\Inno Setup 6\ISCC.exe"
if not defined ISCC if exist "%LOCALAPPDATA%\Programs\Inno Setup 6\ISCC.exe" set "ISCC=%LOCALAPPDATA%\Programs\Inno Setup 6\ISCC.exe"

if defined ISCC (
    "%ISCC%" packaging\installer.iss
    if %errorlevel%==0 (
        echo Installer built: 看盘小助手_Setup.exe
    )
) else (
    echo Inno Setup 6 not found. Skipped Setup.exe generation.
    echo Install Inno Setup 6 to build 看盘小助手_Setup.exe automatically.
)

echo.
echo Build complete!
echo   Installer    : 看盘小助手_Setup.exe
echo   Portable zip : 看盘小助手-绿色免安装版.zip
echo   Unpacked dir : dist\看盘小助手\看盘小助手.exe
pause
