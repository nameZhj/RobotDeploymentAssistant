@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo ========================================================
echo   ChoreoNexus - Robot Deployment Assistant Packaging
echo ========================================================
echo.
if /I "%~1"=="--installer-only" goto :build_installer

python -m PyInstaller --noconfirm --clean --windowed ^
    --name ChoreoNexus ^
    --icon app_icon.ico ^
    --exclude-module PyQt5 ^
    --exclude-module PyQt6 ^
    --exclude-module PySide2 ^
    --exclude-module qtpy ^
    --exclude-module webview.platforms.qt ^
    --hidden-import src.services.studio_launcher ^
    --hidden-import src.persistence.studio_slice_merger ^
    --hidden-import OpenGL.GL.shaders ^
    --hidden-import OpenGL.platform.win32 ^
    --hidden-import OpenGL.arrays.numpymodule ^
    --add-data "configs;configs" ^
    --add-data "web;web" ^
    --add-data "preview;preview" ^
    --add-data "assets;assets" ^
    --add-data "backend/models;backend/models" ^
    main.py
if errorlevel 1 (
    echo.
    echo [ERROR] Packaging failed. Ensure pyinstaller is installed: pip install pyinstaller
    echo.
    pause
    exit /b 1
)
echo.
echo [SUCCESS] Build output generated under dist\ChoreoNexus.

:build_installer
if not exist "dist\ChoreoNexus\ChoreoNexus.exe" (
    echo [ERROR] Missing dist\ChoreoNexus\ChoreoNexus.exe. Run build.bat without --installer-only first.
    pause
    exit /b 1
)

set "ISCC_EXE="
for /f "delims=" %%I in ('where iscc 2^>nul') do if not defined ISCC_EXE set "ISCC_EXE=%%I"
if not defined ISCC_EXE if exist "%ProgramFiles(x86)%\Inno Setup 6\ISCC.exe" set "ISCC_EXE=%ProgramFiles(x86)%\Inno Setup 6\ISCC.exe"
if not defined ISCC_EXE if exist "%ProgramFiles%\Inno Setup 6\ISCC.exe" set "ISCC_EXE=%ProgramFiles%\Inno Setup 6\ISCC.exe"
if not defined ISCC_EXE if exist "%LOCALAPPDATA%\Programs\Inno Setup 6\ISCC.exe" set "ISCC_EXE=%LOCALAPPDATA%\Programs\Inno Setup 6\ISCC.exe"

if defined ISCC_EXE (
    echo.
    echo [INFO] Building Windows Setup Wizard via Inno Setup...
    "%ISCC_EXE%" "installer\ChoreoNexus.iss"
    if errorlevel 1 (
        echo [ERROR] Installer wizard build failed.
        pause
        exit /b 1
    )
    echo [SUCCESS] Setup wizard generated under dist_installer\.
) else (
    echo [WARN] Inno Setup 6 ^(ISCC.exe^) not found; skipped installer wizard generation.
)
echo.
pause
