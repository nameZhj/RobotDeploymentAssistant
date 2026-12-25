@echo off
setlocal EnableExtensions
chcp 65001 >nul
set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"
cd /d "%~dp0"

set "MODE_INSTALLER_ONLY=0"
set "MODE_PUBLISH="
set "CUSTOM_TAG="

:parse_args
if "%~1"=="" goto :args_done
if /I "%~1"=="--help" goto :show_help
if /I "%~1"=="-h" goto :show_help
if /I "%~1"=="--installer-only" (
    set "MODE_INSTALLER_ONLY=1"
    shift
    goto :parse_args
)
if /I "%~1"=="--publish" (
    set "MODE_PUBLISH=yes"
    shift
    goto :parse_args
)
if /I "%~1"=="--publish-only" (
    set "MODE_PUBLISH=only"
    shift
    goto :parse_args
)
if /I "%~1"=="--no-publish" (
    set "MODE_PUBLISH=no"
    shift
    goto :parse_args
)
if /I "%~1"=="--tag" (
    if "%~2"=="" (
        echo [错误] 参数 --tag 缺少版本号，例如：--tag v2.0.0
        exit /b 1
    )
    set "CUSTOM_TAG=%~2"
    shift
    shift
    goto :parse_args
)
echo [错误] 未知参数: %~1
echo 请运行 build.bat --help 查看可用参数。
exit /b 1

:show_help
echo ========================================================
echo   LingCrew 灵伍 - 上位机打包与 GitHub Releases 发布脚本
echo ========================================================
echo 用法:
echo   build.bat                     完整打包 + 生成安装向导 + 交互确认是否发布到 GitHub
echo   build.bat --publish           完整打包 + 生成安装向导 + 自动发布到 GitHub Releases
echo   build.bat --installer-only    跳过 PyInstaller，仅重编安装向导并可发布到 GitHub
echo   build.bat --publish-only      跳过打包与编译，直接将已有安装包发布到 GitHub
echo   build.bat --no-publish        仅打包与编译安装向导，跳过 GitHub 发布提示
echo   build.bat --tag v2.0.0        指定发布到 GitHub Releases 的标签名（可与上面参数组合）
echo   build.bat --help / -h         显示本帮助信息
exit /b 0

:args_done
echo ========================================================
echo   LingCrew 灵伍 - 上位机打包发布工具
echo ========================================================
echo.

if "%MODE_PUBLISH%"=="only" goto :publish_github
if "%MODE_INSTALLER_ONLY%"=="1" goto :build_installer

echo [步骤 1/3] 正在使用 PyInstaller 打包上位机程序...
python -m PyInstaller --noconfirm --clean --windowed ^
    --name ChoreoNexus ^
    --icon assets\brand\LingCrew.ico ^
    --exclude-module PyQt5 ^
    --exclude-module PyQt6 ^
    --exclude-module PySide2 ^
    --exclude-module qtpy ^
    --hidden-import src.services.studio_launcher ^
    --hidden-import PySide6.QtSvgWidgets ^
    --hidden-import src.persistence.studio_slice_merger ^
    --hidden-import OpenGL.GL.shaders ^
    --hidden-import OpenGL.platform.win32 ^
    --hidden-import OpenGL.arrays.numpymodule ^
    --add-data "configs;configs" ^
    --add-data "preview;preview" ^
    --add-data "assets;assets" ^
    --add-data "backend/models;backend/models" ^
    --add-data "../lower_computer/src;lower_computer/src" ^
    --add-data "../lower_computer/main.py;lower_computer" ^
    --add-data "../lower_computer/host_wifi_bridge.py;lower_computer" ^
    --add-data "../lower_computer/start_in_container.sh;lower_computer" ^
    --add-data "../lower_computer/ensure_container_autostart.sh;lower_computer" ^
    --add-data "../scripts/deploy_lower_computer.py;scripts" ^
    --add-data "../scripts/robot_auto_deploy.sh;scripts" ^
    main.py
if errorlevel 1 (
    echo.
    echo [错误] PyInstaller 打包失败，请确认已安装依赖：pip install pyinstaller
    echo.
    pause
    exit /b 1
)
echo.
echo [成功] 已生成可执行程序目录：dist\ChoreoNexus

:build_installer
if not exist "dist\ChoreoNexus\ChoreoNexus.exe" (
    echo [错误] 未找到 dist\ChoreoNexus\ChoreoNexus.exe，请先不带 --installer-only 执行完整打包。
    pause
    exit /b 1
)

set "ISCC_EXE="
for /f "delims=" %%I in ('where iscc 2^>nul') do if not defined ISCC_EXE set "ISCC_EXE=%%I"
if not defined ISCC_EXE if exist "%ProgramFiles(x86)%\Inno Setup 6\ISCC.exe" set "ISCC_EXE=%ProgramFiles(x86)%\Inno Setup 6\ISCC.exe"
if not defined ISCC_EXE if exist "%ProgramFiles%\Inno Setup 6\ISCC.exe" set "ISCC_EXE=%ProgramFiles%\Inno Setup 6\ISCC.exe"
if not defined ISCC_EXE if exist "%LOCALAPPDATA%\Programs\Inno Setup 6\ISCC.exe" set "ISCC_EXE=%LOCALAPPDATA%\Programs\Inno Setup 6\ISCC.exe"

if not defined ISCC_EXE (
    echo [警告] 未检测到 Inno Setup 6（ISCC.exe），无法生成安装向导。
    if "%MODE_PUBLISH%"=="yes" (
        echo [错误] 因缺少安装向导文件，已中止自动发布到 GitHub Releases。
        pause
        exit /b 1
    )
    goto :done_ok
)

echo.
echo [步骤 2/3] 正在使用 Inno Setup 编译 Windows 安装包...
"%ISCC_EXE%" "installer\ChoreoNexus.iss"
if errorlevel 1 (
    echo [错误] 安装包编译失败。
    pause
    exit /b 1
)
echo [成功] 已生成 Windows 安装包至 dist_installer\ 目录。

if "%MODE_PUBLISH%"=="no" goto :done_ok
if "%MODE_PUBLISH%"=="yes" goto :publish_github

echo.
set "DO_PUB="
set /p "DO_PUB=是否立即将安装包推送发布到 GitHub Releases？[Y/n]（直接回车默认推送）: "
if not defined DO_PUB goto :publish_github
if /I "%DO_PUB%"=="Y" goto :publish_github
if /I "%DO_PUB%"=="YES" goto :publish_github
echo [提示] 已跳过 GitHub Releases 发布。后续可执行 build.bat --publish-only 单独推送。
goto :done_ok

:publish_github
echo.
echo [步骤 3/3] 正在将安装包推送发布到 GitHub Releases...
if defined CUSTOM_TAG (
    python "scripts\publish_github_release.py" --tag "%CUSTOM_TAG%"
) else (
    python "scripts\publish_github_release.py"
)
if errorlevel 1 (
    echo.
    echo [错误] GitHub Releases 发布失败，请检查网络连接或 GitHub 登录凭据（GH_TOKEN / Git Credential Manager）。
    pause
    exit /b 1
)

:done_ok
echo.
echo [完成] 全部任务执行完毕。
pause
exit /b 0
