@echo off
chcp 65001 >nul
cd /d "%~dp0"

set PID_FILE=.service.pid
set STOPPED=0

echo 正在停止语音转写服务...

:: ── 方法1：通过 PID 文件精确停止 ──────────────────────────────
if exist %PID_FILE% (
    for /f %%p in (%PID_FILE%) do (
        echo [PID] 停止进程 %%p
        taskkill /F /PID %%p >nul 2>&1
        set STOPPED=1
    )
    del %PID_FILE% >nul 2>&1
)

:: ── 方法2：通过窗口标题停止 ──────────────────────────────────
taskkill /F /FI "WINDOWTITLE eq Bili-fei-WebService*" >nul 2>&1
taskkill /F /FI "WINDOWTITLE eq Bili-fei-Tunnel*" >nul 2>&1

:: ── 方法3：停止 cloudflared ───────────────────────────────────
taskkill /F /IM cloudflared.exe >nul 2>&1

:: ---- 方法4：停止 ffmpeg 进程 ----
taskkill /F /IM ffmpeg.exe >nul 2>&1
echo [清理] 已清理 ffmpeg 进程

:: ── 清理残留端口占用 ─────────────────────────────────────────
for %%p in (9000 8000) do (
    netstat -ano | findstr ":%%p " | findstr "LISTENING" >nul
    if !errorlevel! equ 0 (
        echo [清理] 释放端口 %%p...
        for /f "tokens=5" %%a in ('netstat -ano ^| findstr ":%%p " ^| findstr "LISTENING"') do (
            taskkill /F /PID %%a >nul 2>&1
        )
    )
)

echo 服务已停止
timeout /t 1 /nobreak >nul
