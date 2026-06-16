# Bili-Fei 守护脚本
# 用法：双击 start_daemon.bat 运行，或在控制面板启动服务后自动拉起
# 职责：定期检查 python(9000) / cloudflared，崩溃则自动拉起

$ErrorActionPreference = "SilentlyContinue"

# ── 自动检测项目根目录 ──────────────────────────────────────
$ProjectDir = Split-Path -Parent (Split-Path -Parent $PSCommandPath)
$Port = 9000
$CheckIntervalSec = 10
$LogDir = Join-Path $ProjectDir "logs"
$DaemonLog = Join-Path $LogDir "daemon.log"
$PythonLog = Join-Path $LogDir "web_service.log"
$CloudflaredLog = Join-Path $LogDir "cloudflared.log"

if (-not (Test-Path $LogDir)) { New-Item -ItemType Directory -Path $LogDir | Out-Null }

function Log($msg) {
    $line = "{0} {1}" -f (Get-Date -Format "yyyy-MM-dd HH:mm:ss"), $msg
    Add-Content -Path $DaemonLog -Value $line
    Write-Host $line
}

# ── 检测：端口 $Port 是否有 python 监听 ─────────────────────
function Test-PythonAlive {
    $conn = Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue
    if ($conn) { return $true }
    return $false
}

# ── 检测：cloudflared 是否在跑 ─────────────────────────────
function Test-CloudflaredAlive {
    return [bool](Get-Process -Name cloudflared -ErrorAction SilentlyContinue)
}

# ── 查找 Python 可执行文件 ──────────────────────────────────
function Find-Python {
    # 优先使用虚拟环境
    $venvPython = Join-Path $ProjectDir "venv\Scripts\python.exe"
    if (Test-Path $venvPython) { return $venvPython }
    # 其次使用系统 PATH
    $sysPython = (Get-Command "python" -ErrorAction SilentlyContinue).Source
    if ($sysPython) { return $sysPython }
    # 最后尝试 python3
    $sysPython3 = (Get-Command "python3" -ErrorAction SilentlyContinue).Source
    if ($sysPython3) { return $sysPython3 }
    return $null
}

# ── 查找 cloudflared 可执行文件 ─────────────────────────────
function Find-Cloudflared {
    # 优先项目 tools 目录
    $localCf = Join-Path $ProjectDir "tools\cloudflared.exe"
    if (Test-Path $localCf) { return $localCf }
    # 程序文件目录
    $progCf = "C:\Program Files (x86)\cloudflared\cloudflared.exe"
    if (Test-Path $progCf) { return $progCf }
    # PATH
    $sysCf = (Get-Command "cloudflared" -ErrorAction SilentlyContinue).Source
    if ($sysCf) { return $sysCf }
    return $null
}

# ── 启动：Python web 服务 ─────────────────────────────────
function Start-Python {
    $pythonExe = Find-Python
    if (-not $pythonExe) {
        Log "[FAIL] 未找到 Python 可执行文件"
        return $false
    }

    Log "[ACTION] 启动 Python web 服务..."
    $ps1 = Join-Path $ProjectDir "src\web_service.py"

    Start-Process -FilePath $pythonExe `
        -ArgumentList $ps1, "--port", $Port `
        -WorkingDirectory $ProjectDir `
        -WindowStyle Minimized `
        -RedirectStandardOutput $PythonLog `
        -RedirectStandardError "$PythonLog.err"

    $timeout = 15
    while ($timeout -gt 0) {
        Start-Sleep -Seconds 1
        $conn = Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue
        if ($conn) {
            $pidFile = Join-Path $ProjectDir ".service.pid"
            Set-Content -Path $pidFile -Value $conn.OwningProcess
            Log "[OK] Python 服务启动，PID=$($conn.OwningProcess)"
            return $true
        }
        $timeout--
    }
    Log "[FAIL] Python 服务启动超时"
    return $false
}

# ── 启动：Cloudflare Tunnel ──────────────────────────────
function Start-Cloudflared {
    $cfExe = Find-Cloudflared
    if (-not $cfExe) {
        Log "[SKIP] 未找到 cloudflared.exe，跳过 Tunnel"
        return $false
    }

    Log "[ACTION] 启动 Cloudflare Tunnel..."
    $envFile = Join-Path $ProjectDir ".env"
    $tunnelToken = $null
    if (Test-Path $envFile) {
        $tokenLine = Get-Content $envFile | Where-Object { $_ -match "^CLOUDFLARED_TUNNEL_TOKEN=(.+)" }
        if ($tokenLine) { $tunnelToken = $Matches[1].Trim() }
    }
    if (-not $tunnelToken) {
        Log "[SKIP] 未配置 CLOUDFLARED_TUNNEL_TOKEN"
        return $false
    }

    Stop-Process -Name cloudflared -Force -ErrorAction SilentlyContinue
    Start-Sleep -Seconds 1
    Start-Process -FilePath $cfExe `
        -ArgumentList "tunnel", "run", "--token", $tunnelToken `
        -WindowStyle Minimized `
        -RedirectStandardOutput $CloudflaredLog `
        -RedirectStandardError "$CloudflaredLog.err"
    Log "[OK] cloudflared 已启动，等待连接..."
    Start-Sleep -Seconds 5
    return $true
}

# ── 主循环 ──────────────────────────────────────────────
Log "=========================================="
Log "Bili-Fei 守护进程已启动（检查间隔 ${CheckIntervalSec}s）"
Log "项目目录: $ProjectDir"
Log "=========================================="

# 启动时先确保进程都跑起来
if (-not (Test-PythonAlive)) { Start-Python | Out-Null }
if (-not (Test-CloudflaredAlive)) { Start-Cloudflared | Out-Null }

while ($true) {
    # 1. Python 必须活着（这是核心）
    if (-not (Test-PythonAlive)) {
        Log "[WARN] Python 服务不在运行"
        Start-Python | Out-Null
    }

    # 2. cloudflared 进程在就行
    if (-not (Test-CloudflaredAlive)) {
        Log "[WARN] cloudflared 不在运行"
        Start-Cloudflared | Out-Null
    }

    Start-Sleep -Seconds $CheckIntervalSec
}
