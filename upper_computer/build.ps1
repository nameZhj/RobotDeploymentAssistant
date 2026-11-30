param(
    [switch]$InstallerOnly
)

$ErrorActionPreference = 'Stop'
Write-Host '========================================================' -ForegroundColor Cyan
Write-Host '  ChoreoNexus - 机器人集群编排与部署助手打包脚本' -ForegroundColor Cyan
Write-Host '========================================================'
Write-Host ''

Push-Location $PSScriptRoot
try {
    if (-not $InstallerOnly) {
        python -m PyInstaller --noconfirm --clean --windowed `
            --name ChoreoNexus `
            --icon app_icon.ico `
            --exclude-module PyQt5 `
            --exclude-module PyQt6 `
            --exclude-module PySide2 `
            --exclude-module qtpy `
            --exclude-module webview.platforms.qt `
            --hidden-import src.services.studio_launcher `
            --hidden-import src.persistence.studio_slice_merger `
            --hidden-import OpenGL.GL.shaders `
            --hidden-import OpenGL.platform.win32 `
            --hidden-import OpenGL.arrays.numpymodule `
            --add-data 'configs;configs' `
            --add-data 'web;web' `
            --add-data 'preview;preview' `
            --add-data 'assets;assets' `
            --add-data 'backend/models;backend/models' `
            main.py
        if ($LASTEXITCODE -ne 0) {
            Write-Host ''
            Write-Host '[ERROR] 打包失败，请确认已安装 PyInstaller (pip install pyinstaller)。' -ForegroundColor Red
            exit 1
        }
        Write-Host ''
        Write-Host '[SUCCESS] 已生成可执行程序至 dist\ChoreoNexus！' -ForegroundColor Green
    }

    if (-not (Test-Path 'dist\ChoreoNexus\ChoreoNexus.exe')) {
        Write-Host '[ERROR] 未找到 dist\ChoreoNexus\ChoreoNexus.exe，请先不带 -InstallerOnly 执行打包。' -ForegroundColor Red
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
        Write-Host "[INFO] 正在使用 Inno Setup 编译安装向导: $isccExe" -ForegroundColor Cyan
        & $isccExe 'installer\ChoreoNexus.iss'
        if ($LASTEXITCODE -ne 0) {
            Write-Host '[ERROR] 安装向导编译失败。' -ForegroundColor Red
            exit 1
        }
        Write-Host '[SUCCESS] 已生成 Windows 安装向导至 dist_installer\！' -ForegroundColor Green
    } else {
        Write-Host '[WARN] 未检测到 Inno Setup 6 (ISCC.exe)，已跳过安装向导生成。' -ForegroundColor Yellow
    }
} finally {
    Pop-Location
}
