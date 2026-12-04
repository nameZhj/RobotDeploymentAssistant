<#
.SYNOPSIS
    一键部署 lower_computer 到 G1 机器人正在运行的 vsis_g1 Docker 容器中。
.DESCRIPTION
    1. 将 lower_computer 增量打包（强制 LF 换行）并部署到现有容器 vsis_g1 的 /opt/vsis_lower_computer，不重建容器、不修改容器内其它工程文件。
    2. 按 lora_transport.txt (udp:127.0.0.1:8899;127.0.0.1:8900) 固定绑定本机 UDP 源端口 127.0.0.1:8900 向 127.0.0.1:8899 收发运控帧。
    3. 在宿主机部署仅绑定 127.0.0.1 的回环桥接服务（/opt/vsis_lower_host_bridge），用于容器内通过 nmcli 管理无线 Wi-Fi 及查询 Docker 状态。
    4. 兼容 Windows PowerShell 5.1 与 PowerShell 7+（UTF-8 with BOM + 控制台 UTF-8 强制设定）。
.EXAMPLE
    .\deploy_lower_computer.ps1
.EXAMPLE
    .\deploy_lower_computer.ps1 -RobotHost 192.168.10.34 -InstallAutoStart
#>
[CmdletBinding()]
param(
    [string]$RobotHost = "auto",
    [string]$User = "unitree",
    [string]$Password = "",
    [string]$Container = "vsis_g1",
    [int]$Port = 8090,
    [int]$BridgePort = 8091,
    [string]$MotionUdpHost = "127.0.0.1",
    [int]$MotionUdpPort = 8899,
    [string]$MotionUdpSourceIp = "127.0.0.1",
    [int]$MotionUdpSourcePort = 8900,
    [switch]$SkipHostBridge,
    [switch]$InstallAutoStart,
    [switch]$EnsureOnly,
    [switch]$EnableAutoSync,
    [int]$AutoSyncInterval = 120
)

$ErrorActionPreference = "Stop"

# 强制 PowerShell 与 Python 子进程统一使用 UTF-8，避免中文输出乱码
try {
    $utf8NoBom = New-Object System.Text.UTF8Encoding($false)
    [Console]::InputEncoding = $utf8NoBom
    [Console]::OutputEncoding = $utf8NoBom
    $OutputEncoding = $utf8NoBom
} catch {
}
$env:PYTHONUTF8 = "1"
$env:PYTHONIOENCODING = "utf-8"

$RepoRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
$DeployPy = Join-Path $RepoRoot "scripts\deploy_lower_computer.py"
if (-not (Test-Path $DeployPy)) {
    Write-Error "未找到部署脚本: $DeployPy"
    exit 1
}

$PythonExe = $null
foreach ($cand in @("python", "python3", "py")) {
    $cmd = Get-Command $cand -ErrorAction SilentlyContinue
    if ($cmd) {
        $PythonExe = $cmd.Source
        break
    }
}
if (-not $PythonExe) {
    Write-Error "未检测到 Python，请确认 python 已加入 PATH。"
    exit 1
}

$prevPw = $env:ROBOT_SSH_PASSWORD
$hadPrevPw = Test-Path Env:\ROBOT_SSH_PASSWORD
$tempPw = $false

try {
    $effectivePw = $Password
    if ([string]::IsNullOrEmpty($effectivePw)) {
        $effectivePw = $env:ROBOT_SSH_PASSWORD
    }
    if ([string]::IsNullOrEmpty($effectivePw)) {
        $sec = Read-Host "请输入机器人 SSH/sudo 密码 (不会回显且不写入脚本)" -AsSecureString
        $bstr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($sec)
        try {
            $effectivePw = [Runtime.InteropServices.Marshal]::PtrToStringAuto($bstr)
        } finally {
            [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($bstr)
        }
    }
    if ([string]::IsNullOrEmpty($effectivePw)) {
        Write-Error "密码不能为空。"
        exit 2
    }

    $env:ROBOT_SSH_PASSWORD = $effectivePw
    $tempPw = $true

    $pyArgs = @(
        $DeployPy,
        "--host", $RobotHost,
        "--user", $User,
        "--container", $Container,
        "--port", "$Port",
        "--bridge-port", "$BridgePort",
        "--motion-udp-host", $MotionUdpHost,
        "--motion-udp-port", "$MotionUdpPort",
        "--motion-udp-source-ip", $MotionUdpSourceIp,
        "--motion-udp-source-port", "$MotionUdpSourcePort"
    )
    if ($SkipHostBridge) { $pyArgs += "--skip-host-bridge" }
    if ($InstallAutoStart) { $pyArgs += "--install-autostart" }
    if ($EnsureOnly) { $pyArgs += "--ensure-only" }
    if ($EnableAutoSync) { $pyArgs += @("--enable-auto-sync", "--auto-sync-interval", "$AutoSyncInterval") }

    Write-Host "=====================================================" -ForegroundColor Cyan
    Write-Host " G1 下位机快速部署工具 (容器=$Container, HTTP=$Port, UDP=${MotionUdpSourcePort}->${MotionUdpPort})" -ForegroundColor Cyan
    Write-Host "=====================================================" -ForegroundColor Cyan

    & $PythonExe @pyArgs
    $exitCode = $LASTEXITCODE
    if ($exitCode -ne 0) {
        Write-Error "部署失败，退出码: $exitCode"
        exit $exitCode
    }
    Write-Host "部署及实机自检全部完成。" -ForegroundColor Green
} finally {
    if ($tempPw) {
        if ($hadPrevPw) {
            $env:ROBOT_SSH_PASSWORD = $prevPw
        } else {
            Remove-Item Env:\ROBOT_SSH_PASSWORD -ErrorAction SilentlyContinue
        }
    }
}
