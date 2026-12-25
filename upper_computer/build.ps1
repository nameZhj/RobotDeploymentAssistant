param(
    [switch]$InstallerOnly,
    [switch]$Publish,
    [switch]$PublishOnly,
    [string]$Tag = ''
)

$ErrorActionPreference = 'Stop'
$env:PYTHONUTF8 = '1'
$env:PYTHONIOENCODING = 'utf-8'
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8

Write-Host '========================================================' -ForegroundColor Cyan
Write-Host '  LingCrew 灵伍 - 上位机打包发布脚本' -ForegroundColor Cyan
Write-Host '========================================================' -ForegroundColor Cyan
Write-Host ''

Push-Location $PSScriptRoot
try {
    if (-not $PublishOnly) {
        if (-not $InstallerOnly) {
            python -m PyInstaller --noconfirm --clean --windowed `
                --name ChoreoNexus `
                --icon assets\brand\LingCrew.ico `
                --exclude-module PyQt5 `
                --exclude-module PyQt6 `
                --exclude-module PySide2 `
                --exclude-module qtpy `
                --hidden-import src.services.studio_launcher `
                --hidden-import PySide6.QtSvgWidgets `
                --hidden-import src.persistence.studio_slice_merger `
                --hidden-import OpenGL.GL.shaders `
                --hidden-import OpenGL.platform.win32 `
                --hidden-import OpenGL.arrays.numpymodule `
                --add-data 'configs;configs' `
                --add-data 'preview;preview' `
                --add-data 'assets;assets' `
                --add-data 'backend/models;backend/models' `
                --add-data '../lower_computer/src;lower_computer/src' `
                --add-data '../lower_computer/main.py;lower_computer' `
                --add-data '../lower_computer/host_wifi_bridge.py;lower_computer' `
                --add-data '../lower_computer/start_in_container.sh;lower_computer' `
                --add-data '../lower_computer/ensure_container_autostart.sh;lower_computer' `
                --add-data '../scripts/deploy_lower_computer.py;scripts' `
                --add-data '../scripts/robot_auto_deploy.sh;scripts' `
                main.py
            if ($LASTEXITCODE -ne 0) {
                Write-Host ''
                Write-Host '[错误] 打包失败，请确认已安装 PyInstaller (pip install pyinstaller)。' -ForegroundColor Red
                exit 1
            }
            Write-Host ''
            Write-Host '[成功] 已生成可执行程序至 dist\ChoreoNexus！' -ForegroundColor Green
        }

        if (-not (Test-Path 'dist\ChoreoNexus\ChoreoNexus.exe')) {
            Write-Host '[错误] 未找到 dist\ChoreoNexus\ChoreoNexus.exe，请先不带 -InstallerOnly 执行打包。' -ForegroundColor Red
            exit 1
        }

        $isccCmd = Get-Command iscc -ErrorAction SilentlyContinue
        $candidates = @(
            $(if ($isccCmd) { $isccCmd.Source }),
            "${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe",
            "$env:ProgramFiles\Inno Setup 6\ISCC.exe",
            "$env:LOCALAPPDATA\Programs\Inno Setup 6\ISCC.exe"
        ) | Where-Object { $_ -and (Test-Path $_) }
        $isccExe = $candidates | Select-Object -First 1

        if ($isccExe) {
            Write-Host ''
            Write-Host "[信息] 正在使用 Inno Setup 编译安装向导: $isccExe" -ForegroundColor Cyan
            & $isccExe 'installer\ChoreoNexus.iss'
            if ($LASTEXITCODE -ne 0) {
                Write-Host '[错误] 安装向导编译失败。' -ForegroundColor Red
                exit 1
            }
            Write-Host '[成功] 已生成 Windows 安装向导至 dist_installer\！' -ForegroundColor Green
        } else {
            Write-Host '[警告] 未检测到 Inno Setup 6 (ISCC.exe)，已跳过安装向导生成。' -ForegroundColor Yellow
            if ($Publish) {
                Write-Host '[错误] 缺少安装向导，无法发布到 GitHub Releases。' -ForegroundColor Red
                exit 1
            }
        }
    }

    if ($Publish -or $PublishOnly) {
        Write-Host ''
        Write-Host '[信息] 正在将安装包推送发布到 GitHub Releases...' -ForegroundColor Cyan
        if ($Tag) {
            python scripts\publish_github_release.py --tag $Tag
        } else {
            python scripts\publish_github_release.py
        }
        if ($LASTEXITCODE -ne 0) {
            Write-Host '[错误] GitHub Releases 发布失败。' -ForegroundColor Red
            exit 1
        }
    }
} finally {
    Pop-Location
}
