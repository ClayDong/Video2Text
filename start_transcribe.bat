@echo off
chcp 65001 >nul
cd /d "%~dp0"

set PID_FILE=.service.pid
set PORT=9000

:: ── 检查是否已在运行 ──────────────────────────────────────────
if exist %PID_FILE% (
    for /f %%p in (%PID_FILE%) do (
        tasklist /FI "PID eq %%p" /NH 2>nul | findstr /I "python" >nul
        if !errorlevel! equ 0 (
            echo [信息] 服务已在运行 (PID=%%p)
            echo   本机: http://127.0.0.1:%PORT%
            goto :end
        )
    )
    del %PID_FILE% >nul 2>&1
)

:: ── 清理残留端口占用 ──────────────────────────────────────────
netstat -ano | findstr ":%PORT% " | findstr "LISTENING" >nul
if %errorlevel% equ 0 (
    echo [清理] 端口 %PORT% 被占用，正在释放...
    for /f "tokens=5" %%a in ('netstat -ano ^| findstr ":%PORT% " ^| findstr "LISTENING"') do (
        taskkill /F /PID %%a >nul 2>&1
    )
    timeout /t 2 /nobreak >nul
)

:: ── 启动 Web 服务 ─────────────────────────────────────────────
echo [1/2] 启动语音转写服务...
start "Bili-fei-WebService" /min cmd /c "python src\web_service.py --port %PORT%"

:: 等待服务就绪（最多 15 秒）
set READY=0
for /l %%i in (1,1,15) do (
    if !READY! equ 0 (
        timeout /t 1 /nobreak >nul
        powershell -Command "try { $r = Invoke-WebRequest -Uri 'http://127.0.0.1:%PORT%/health' -UseBasicParsing -TimeoutSec 2; if ($r.StatusCode -eq 200) { exit 0 } } catch {}" >nul 2>&1
        if !errorlevel! equ 0 (
            set READY=1
        )
    )
)

if %READY% equ 0 (
    echo [警告] 服务未在 15 秒内就绪，请检查日志
    goto :tunnel
)

echo [OK] Web 服务已就绪

:: ── 启动 Cloudflare Tunnel ────────────────────────────────────
:tunnel
echo [2/2] 启动 Cloudflare Tunnel...
set CF_EXE=
if exist "C:\Program Files (x86)\cloudflared\cloudflared.exe" set "CF_EXE=C:\Program Files (x86)\cloudflared\cloudflared.exe"
if exist "tools\cloudflared.exe" set "CF_EXE=tools\cloudflared.exe"

if not defined CF_EXE (
    echo [警告] 未找到 cloudflared，跳过 Tunnel 启动
    goto :done
)

:: 优先用 Tunnel Token（从 .env 读取）
for /f "tokens=1,* delims==" %%a in ('findstr /B "CLOUDFLARED_TUNNEL_TOKEN=" .env 2^>nul') do set "TUNNEL_TOKEN=%%b"
if defined TUNNEL_TOKEN (
    echo [Tunnel] 使用 Token 方式启动（请查看 .env 中配置的域名）...
    start "Bili-fei-Tunnel" /min "%CF_EXE%" tunnel run --token %TUNNEL_TOKEN%
) else (
    echo [Tunnel] 使用 config 文件方式启动...
    if exist tools\tunnel.yml (
        start "Bili-fei-Tunnel" /min "%CF_EXE%" tunnel --config tools\tunnel.yml run transcribe
    ) else (
        echo [跳过] 未找到 tunnel.yml 配置文件
    )
)

echo.
echo ══════════════════════════════════════════
echo   语音转写服务已启动
echo   本机: http://127.0.0.1:%PORT%
echo ══════════════════════════════════════════
echo.
echo 关闭此窗口不会停止服务
echo 停止服务请运行 stop.bat

:end
if "%1" neq "no_pause" pause
