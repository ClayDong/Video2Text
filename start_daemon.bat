@echo off
REM 启动 Bili-Fei 守护进程（无窗口）
REM 双击运行后最小化到任务栏，定期检查进程

cd /d "%~dp0"
if not exist "logs" mkdir "logs"

REM 用 PowerShell -WindowStyle Hidden 启动（彻底无窗口）
start "Bili-Fei-Daemon" /min powershell -ExecutionPolicy Bypass -WindowStyle Hidden -File "%~dp0tools\daemon.ps1"

echo [OK] Bili-Fei 守护进程已启动（最小化到任务栏）
echo 查看日志：logs\daemon.log
echo 停止守护：在任务管理器结束 powershell.exe
pause
