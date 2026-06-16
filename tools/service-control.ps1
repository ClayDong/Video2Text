# Bili-Fei 服务控制面板
# 启动 / 停止 / 重启 三合一

$ErrorActionPreference = "SilentlyContinue"
$ProjectDir = "<project-root>"
$PidFile = Join-Path $ProjectDir ".service.pid"
$Port = 9000

function Test-ServiceRunning {
    $running = $false
    if (Test-Path $PidFile) {
        $svcPid = Get-Content $PidFile -ErrorAction SilentlyContinue
        if ($svcPid) {
            $proc = Get-Process -Id $svcPid -ErrorAction SilentlyContinue
            if ($proc -and $proc.ProcessName -match "python") {
                $running = $true
            }
        }
    }
    if (-not $running) {
        # 检查端口是否在监听
        $listener = Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue
        if ($listener) { $running = $true }
    }
    return $running
}

function Get-ServiceStatus {
    if (Test-ServiceRunning) {
        try {
            $resp = Invoke-WebRequest -Uri "http://127.0.0.1:$Port/health" -UseBasicParsing -TimeoutSec 3
            $json = $resp.Content | ConvertFrom-Json
            return "运行中 | 模式: $($json.mode) | 转写器: $($json.transcriber)"
        } catch {
            return "运行中（健康检查无响应）"
        }
    } else {
        return "已停止"
    }
}

function Start-Service {
    if (Test-ServiceRunning) {
        [System.Windows.Forms.MessageBox]::Show(
            "服务已在运行`n`n$((Get-ServiceStatus))",
            "Bili-Fei 服务",
            "OK",
            "Information"
        )
        return
    }

    # 清理残留
    if (Test-Path $PidFile) { Remove-Item $PidFile -Force }

    # 启动 Web 服务
    $webProc = Start-Process -FilePath "cmd.exe" `
        -ArgumentList "/c", "cd /d $ProjectDir && python src\web_service.py --port $Port" `
        -WindowStyle Minimized -PassThru

    # 等待就绪
    $ready = $false
    for ($i = 0; $i -lt 20; $i++) {
        Start-Sleep -Seconds 1
        try {
            $resp = Invoke-WebRequest -Uri "http://127.0.0.1:$Port/health" -UseBasicParsing -TimeoutSec 2
            if ($resp.StatusCode -eq 200) { $ready = $true; break }
        } catch {}
    }

    if (-not $ready) {
        [System.Windows.Forms.MessageBox]::Show(
            "服务启动超时，请检查日志",
            "Bili-Fei 服务",
            "OK",
            "Warning"
        )
        return
    }

    # 启动 Tunnel
    $publicUrl = Start-Tunnel

    if ($publicUrl) {
        [System.Windows.Forms.MessageBox]::Show(
            "服务已启动`n`n本机: http://127.0.0.1:$Port`n外网: $publicUrl",
            "Bili-Fei 服务",
            "OK",
            "Information"
        )
    } else {
        [System.Windows.Forms.MessageBox]::Show(
            "服务已启动（仅本机）`n`n本机: http://127.0.0.1:$Port`n`n外网 Tunnel 启动失败，请检查网络",
            "Bili-Fei 服务",
            "OK",
            "Warning"
        )
    }
}

function Start-Tunnel {
    # 优先 Cloudflare Tunnel，失败回退 bore
    $cfPublicUrl = Start-CloudflareTunnel
    if ($cfPublicUrl) { return $cfPublicUrl }

    Write-Host "Cloudflare Tunnel 失败，尝试 bore..."
    $boreUrl = Start-BoreTunnel
    if ($boreUrl) { return $boreUrl }

    return $null
}

function Start-CloudflareTunnel {
    $cfPaths = @(
        "C:\Program Files (x86)\cloudflared\cloudflared.exe",
        "C:\Program Files\cloudflared\cloudflared.exe",
        (Join-Path $ProjectDir "tools\cloudflared.exe")
    )
    $cfExe = $cfPaths | Where-Object { Test-Path $_ } | Select-Object -First 1
    if (-not $cfExe) { return $null }

    # 优先用 Tunnel Token
    $envFile = Join-Path $ProjectDir ".env"
    $tunnelToken = $null
    if (Test-Path $envFile) {
        $tokenLine = Get-Content $envFile | Where-Object { $_ -match "^CLOUDFLARED_TUNNEL_TOKEN=(.+)" }
        if ($tokenLine) { $tunnelToken = $Matches[1].Trim() }
    }

    try {
        if ($tunnelToken) {
            Start-Process -FilePath $cfExe `
                -ArgumentList "tunnel", "run", "--token", $tunnelToken `
                -WindowStyle Minimized
        } else {
            Start-Process -FilePath $cfExe `
                -ArgumentList "tunnel", "--config", (Join-Path $ProjectDir "tools\tunnel.yml"), "run", "transcribe" `
                -WindowStyle Minimized
        }
        Start-Sleep -Seconds 5

        # 验证 Cloudflare 域名是否可达
        try {
            $null = Invoke-WebRequest -Uri "https://transcribe.example.com/health" -UseBasicParsing -TimeoutSec 8
            return "https://transcribe.example.com"
        } catch {
            Write-Host "Cloudflare 域名验证失败: $_"
            Get-Process -Name cloudflared -ErrorAction SilentlyContinue | Stop-Process -Force
            return $null
        }
    } catch {
        return $null
    }
}

function Start-BoreTunnel {
    $boreExe = Join-Path $ProjectDir "tools\bore.exe"
    if (-not (Test-Path $boreExe)) { return $null }

    $logFile = Join-Path $ProjectDir "bore.log"
    try {
        $proc = Start-Process -FilePath $boreExe `
            -ArgumentList "local", "$Port", "--to", "bore.pub" `
            -WindowStyle Minimized `
            -RedirectStandardOutput $logFile `
            -PassThru
        Start-Sleep -Seconds 3

        # 从日志提取端口
        $log = Get-Content $logFile -ErrorAction SilentlyContinue
        $port = ($log | Select-String "listening at bore.pub:(\d+)" | ForEach-Object { $_.Matches[0].Groups[1].Value }) | Select-Object -First 1

        if ($port) {
            $url = "http://bore.pub:$port"
            try {
                $null = Invoke-WebRequest -Uri "$url/health" -UseBasicParsing -TimeoutSec 8
                return $url
            } catch {
                return $null
            }
        }
        return $null
    } catch {
        return $null
    }
}

function Stop-Service {
    # 通过 PID 文件
    if (Test-Path $PidFile) {
        $svcPid = Get-Content $PidFile -ErrorAction SilentlyContinue
        if ($svcPid) { Stop-Process -Id $svcPid -Force -ErrorAction SilentlyContinue }
        Remove-Item $PidFile -Force -ErrorAction SilentlyContinue
    }

    # 通过窗口标题
    Get-Process -Name cmd -ErrorAction SilentlyContinue | Where-Object {
        $_.MainWindowTitle -like "Bili-fei-*"
    } | Stop-Process -Force -ErrorAction SilentlyContinue

    # cloudflared 和 bore
    Get-Process -Name cloudflared -ErrorAction SilentlyContinue | Stop-Process -Force
    Get-Process -Name bore -ErrorAction SilentlyContinue | Stop-Process -Force

    # 端口残留
    Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue | ForEach-Object {
        Stop-Process -Id $_.OwningProcess -Force -ErrorAction SilentlyContinue
    }

    [System.Windows.Forms.MessageBox]::Show(
        "服务已停止",
        "Bili-Fei 服务",
        "OK",
        "Information"
    )
}

function Restart-Service {
    Stop-Service
    Start-Sleep -Seconds 2
    Start-Service
}

# ── GUI 菜单 ──────────────────────────────────────────────────
Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing

$form = New-Object System.Windows.Forms.Form
$form.Text = "Bili-Fei 服务控制"
$form.Size = New-Object System.Drawing.Size(360, 300)
$form.StartPosition = "CenterScreen"
$form.FormBorderStyle = "FixedDialog"
$form.MaximizeBox = $false
$form.BackColor = [System.Drawing.Color]::FromArgb(15, 15, 15)

# 标题
$title = New-Object System.Windows.Forms.Label
$title.Text = "语音转写服务"
$title.Font = New-Object System.Drawing.Font("Microsoft YaHei", 16, "Bold")
$title.ForeColor = [System.Drawing.Color]::White
$title.TextAlign = "MiddleCenter"
$title.Size = New-Object System.Drawing.Size(320, 40)
$title.Location = New-Object System.Drawing.Point(20, 15)
$form.Controls.Add($title)

# 状态
$statusLabel = New-Object System.Windows.Forms.Label
$statusLabel.Text = "状态: $(Get-ServiceStatus)"
$statusLabel.Font = New-Object System.Drawing.Font("Microsoft YaHei", 10)
$statusLabel.ForeColor = [System.Drawing.Color]::FromArgb(160, 160, 160)
$statusLabel.TextAlign = "MiddleCenter"
$statusLabel.Size = New-Object System.Drawing.Size(320, 30)
$statusLabel.Location = New-Object System.Drawing.Point(20, 55)
$form.Controls.Add($statusLabel)

# 按钮样式
$btnStyle = @{
    Font = New-Object System.Drawing.Font("Microsoft YaHei", 12, "Bold")
    FlatStyle = "Flat"
    Size = New-Object System.Drawing.Size(280, 45)
}

# 启动按钮
$btnStart = New-Object System.Windows.Forms.Button
$btnStart.Text = "启动服务"
$btnStart.Location = New-Object System.Drawing.Point(40, 100)
$btnStart.BackColor = [System.Drawing.Color]::FromArgb(99, 102, 241)
$btnStart.ForeColor = [System.Drawing.Color]::White
$btnStart.FlatAppearance.BorderSize = 0
foreach ($key in $btnStyle.Keys) { $btnStart.$key = $btnStyle[$key] }
$btnStart.Add_Click({
    $form.Enabled = $false
    Start-Service
    $statusLabel.Text = "状态: $(Get-ServiceStatus)"
    $form.Enabled = $true
})
$form.Controls.Add($btnStart)

# 停止按钮
$btnStop = New-Object System.Windows.Forms.Button
$btnStop.Text = "停止服务"
$btnStop.Location = New-Object System.Drawing.Point(40, 155)
$btnStop.BackColor = [System.Drawing.Color]::FromArgb(239, 68, 68)
$btnStop.ForeColor = [System.Drawing.Color]::White
$btnStop.FlatAppearance.BorderSize = 0
foreach ($key in $btnStyle.Keys) { $btnStop.$key = $btnStyle[$key] }
$btnStop.Add_Click({
    $form.Enabled = $false
    Stop-Service
    $statusLabel.Text = "状态: $(Get-ServiceStatus)"
    $form.Enabled = $true
})
$form.Controls.Add($btnStop)

# 重启按钮
$btnRestart = New-Object System.Windows.Forms.Button
$btnRestart.Text = "重启服务"
$btnRestart.Location = New-Object System.Drawing.Point(40, 210)
$btnRestart.BackColor = [System.Drawing.Color]::FromArgb(34, 197, 94)
$btnRestart.ForeColor = [System.Drawing.Color]::White
$btnRestart.FlatAppearance.BorderSize = 0
foreach ($key in $btnStyle.Keys) { $btnRestart.$key = $btnStyle[$key] }
$btnRestart.Add_Click({
    $form.Enabled = $false
    Restart-Service
    $statusLabel.Text = "状态: $(Get-ServiceStatus)"
    $form.Enabled = $true
})
$form.Controls.Add($btnRestart)

# 打开浏览器链接
$form.Add_Shown({
    $statusLabel.Text = "状态: $(Get-ServiceStatus)"
})

[void]$form.ShowDialog()
