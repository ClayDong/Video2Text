# Bili-fei 看门狗进程模块

"""
看门狗进程模块
- 监控主进程心跳
- 检测崩溃并自动重启
- 记录重启日志
"""

import os
import sys
import time
import signal
import threading
import subprocess
from pathlib import Path
from typing import Optional, Callable, List, Dict, Any
from datetime import datetime
import logging
import json

logger = logging.getLogger(__name__)


class HeartbeatMonitor:
    """心跳监控器"""

    def __init__(
        self,
        heartbeat_file: Optional[Path] = None,
        check_interval: float = 5.0,
        timeout: float = 30.0
    ):
        self.heartbeat_file = heartbeat_file or Path(".heartbeat")
        self.check_interval = check_interval
        self.timeout = timeout
        self._running = False
        self._monitor_thread: Optional[threading.Thread] = None
        self._callbacks: List[Callable[[float], None]] = []
        self._last_heartbeat_time: float = 0
        self._heartbeats_received: int = 0

    def start(self) -> None:
        """启动监控"""
        if self._running:
            return

        self._running = True
        self._last_heartbeat_time = time.time()

        self._monitor_thread = threading.Thread(
            target=self._monitor_loop,
            daemon=True,
            name="HeartbeatMonitor"
        )
        self._monitor_thread.start()
        logger.info(f"心跳监控已启动 (检查间隔: {self.check_interval}s, 超时: {self.timeout}s)")

    def stop(self) -> None:
        """停止监控"""
        self._running = False
        if self._monitor_thread:
            self._monitor_thread.join(timeout=2.0)
            self._monitor_thread = None
        logger.info("心跳监控已停止")

    def _monitor_loop(self) -> None:
        """监控循环"""
        while self._running:
            time.sleep(self.check_interval)
            self._check_heartbeat()

    def _check_heartbeat(self) -> bool:
        """检查心跳是否超时"""
        current_time = time.time()
        elapsed = current_time - self._last_heartbeat_time

        if elapsed > self.timeout:
            # 心跳超时
            logger.warning(f"检测到心跳超时: {elapsed:.1f}s > {self.timeout}s")
            self._notify_heartbeat_timeout(elapsed)
            return False

        # 通知所有回调
        for callback in self._callbacks:
            try:
                callback(elapsed)
            except Exception as e:
                logger.error(f"心跳回调执行失败: {e}")

        return True

    def _notify_heartbeat_timeout(self, elapsed: float) -> None:
        """通知心跳超时事件"""
        logger.error(f"主进程可能已崩溃 (心跳超时 {elapsed:.1f}s)")

    def register_callback(self, callback: Callable[[float], None]) -> None:
        """注册心跳回调"""
        self._callbacks.append(callback)

    def on_heartbeat(self) -> None:
        """记录心跳"""
        self._last_heartbeat_time = time.time()
        self._heartbeats_received += 1

    def get_status(self) -> Dict[str, Any]:
        """获取监控状态"""
        elapsed = time.time() - self._last_heartbeat_time
        return {
            'running': self._running,
            'last_heartbeat': datetime.fromtimestamp(
                self._last_heartbeat_time
            ).strftime("%Y-%m-%d %H:%M:%S") if self._last_heartbeat_time else None,
            'elapsed_seconds': elapsed,
            'heartbeats_received': self._heartbeats_received,
            'timeout': self.timeout
        }


class Watchdog:
    """看门狗 - 监控主进程并在崩溃时重启"""

    def __init__(
        self,
        main_script: str,
        args: Optional[List[str]] = None,
        heartbeat_file: Optional[Path] = None,
        heartbeat_interval: float = 30.0,  # 主进程写入心跳的间隔
        restart_delay: float = 3.0,  # 重启前等待时间
        max_restarts: int = 10,  # 最大重启次数
        restart_log_file: Optional[Path] = None,
        callback: Optional[Callable[['Watchdog', str], None]] = None
    ):
        self.main_script = main_script
        self.args = args or []
        self.heartbeat_file = heartbeat_file or Path(".heartbeat")
        self.heartbeat_interval = heartbeat_interval
        self.restart_delay = restart_delay
        self.max_restarts = max_restarts
        self.restart_log_file = restart_log_file or Path("watchdog_restart.log")
        self._callback = callback

        self._main_process: Optional[subprocess.Popen] = None
        self._monitor_thread: Optional[threading.Thread] = None
        self._restart_count = 0
        self._running = False
        self._shutdown_requested = False
        self._pid: Optional[int] = None

    def start(self) -> int:
        """
        启动看门狗（阻塞调用）

        Returns:
            主进程退出码
        """
        self._running = True
        self._shutdown_requested = False

        # 启动心跳监控
        heartbeat_monitor = HeartbeatMonitor(
            self.heartbeat_file,
            check_interval=self.heartbeat_interval / 2,
            timeout=self.heartbeat_interval * 2
        )
        heartbeat_monitor.register_callback(self._on_heartbeat_update)
        heartbeat_monitor.start()

        # 启动监控线程
        self._monitor_thread = threading.Thread(
            target=self._monitor_loop,
            args=(heartbeat_monitor,),
            daemon=True,
            name="WatchdogMonitor"
        )
        self._monitor_thread.start()

        # 启动主进程
        self._start_main_process()

        # 等待主进程退出
        while self._running:
            time.sleep(1)

        # 清理
        heartbeat_monitor.stop()

        if self._main_process:
            return self._main_process.returncode or 0

        return 0

    def _start_main_process(self) -> None:
        """启动主进程"""
        # 清除旧的心跳文件
        self.heartbeat_file.unlink(missing_ok=True)

        cmd = [sys.executable, self.main_script] + self.args

        logger.info(f"启动主进程: {' '.join(cmd)}")

        try:
            self._main_process = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                bufsize=1,
                preexec_fn=os.setsid if os.name != 'nt' else None
            )
            self._pid = self._main_process.pid
            logger.info(f"主进程已启动 (PID: {self._pid})")

            # 启动输出流处理
            threading.Thread(
                target=self._stream_output,
                args=(self._main_process,),
                daemon=True,
                name="ProcessOutput"
            ).start()

        except Exception as e:
            logger.error(f"启动主进程失败: {e}")
            self._handle_crash("启动失败")

    def _stream_output(self, process: subprocess.Popen) -> None:
        """流式输出主进程日志"""
        if not process.stdout:
            return

        try:
            for line in process.stdout:
                if line:
                    logger.info(f"[主进程] {line.strip()}")
        except Exception as e:
            logger.error(f"流式输出错误: {e}")

    def _monitor_loop(self, heartbeat_monitor: HeartbeatMonitor) -> None:
        """监控循环"""
        while self._running:
            # 检查主进程是否还在运行
            if self._main_process and self._main_process.poll() is not None:
                # 进程已退出
                exit_code = self._main_process.returncode
                logger.warning(f"主进程已退出 (退出码: {exit_code})")
                self._handle_crash(f"进程退出，退出码: {exit_code}")
            else:
                # 检查心跳
                if not heartbeat_monitor._check_heartbeat():
                    logger.warning("检测到心跳超时，可能需要重启")
                    # 不立即重启，等待进程自然退出或下一次检查

            time.sleep(self.heartbeat_interval / 4)

    def _on_heartbeat_update(self, elapsed: float) -> None:
        """心跳更新回调"""
        if not self._shutdown_requested and elapsed > self.heartbeat_interval * 3:
            # 心跳持续超时，可能需要干预
            logger.warning(f"心跳持续异常: {elapsed:.1f}s")

    def _handle_crash(self, reason: str) -> None:
        """处理崩溃/重启"""
        # 记录重启日志
        self._log_restart(reason)

        # 检查重启次数
        if self._restart_count >= self.max_restarts:
            logger.error(f"达到最大重启次数 ({self.max_restarts})，停止看门狗")
            self.stop()
            return

        # 等待延迟时间
        logger.info(f"等待 {self.restart_delay}s 后重启...")
        time.sleep(self.restart_delay)

        # 停止当前进程
        if self._main_process:
            try:
                self._main_process.terminate()
                self._main_process.wait(timeout=5)
            except Exception:
                try:
                    if self._main_process and os.name != 'nt':
                        os.killpg(os.getpgid(self._main_process.pid), signal.SIGTERM)
                except Exception:
                    pass
            self._main_process = None
        self._restart_count += 1
        logger.info(f"第 {self._restart_count} 次重启主进程...")
        self._start_main_process()

    def _log_restart(self, reason: str) -> None:
        """记录重启日志"""
        timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        restart_info = {
            'timestamp': timestamp,
            'restart_count': self._restart_count + 1,
            'reason': reason,
            'pid': self._pid,
            'exit_code': self._main_process.returncode if self._main_process else None
        }

        log_line = json.dumps(restart_info, ensure_ascii=False, indent=None) + '\n'

        try:
            with open(self.restart_log_file, 'a', encoding='utf-8') as f:
                f.write(log_line)
        except Exception as e:
            logger.error(f"写入重启日志失败: {e}")

        # 也输出到标准日志
        logger.warning(f"重启记录: {log_line.strip()}")

    def stop(self) -> None:
        """停止看门狗"""
        logger.info("停止看门狗...")
        self._running = False
        self._shutdown_requested = True

        # 终止主进程
        if self._main_process:
            try:
                self._main_process.terminate()
                self._main_process.wait(timeout=5)
            except Exception:
                try:
                    if self._main_process and os.name != 'nt':
                        os.killpg(os.getpgid(self._main_process.pid), signal.SIGTERM)
                except Exception:
                    try:
                        if self._main_process:
                            self._main_process.kill()
                    except Exception:
                        pass

            self._main_process = None

        logger.info("看门狗已停止")

    def get_status(self) -> Dict[str, Any]:
        """获取看门狗状态"""
        return {
            'running': self._running,
            'restart_count': self._restart_count,
            'max_restarts': self.max_restarts,
            'main_process_running': self._main_process is not None and
                                   self._main_process.poll() is None,
            'pid': self._pid,
            'heartbeat_file': str(self.heartbeat_file)
        }


# 全局看门狗实例
_global_watchdog: Optional[Watchdog] = None


def create_heartbeat_file(heartbeat_file: Optional[Path] = None) -> Path:
    """创建心跳文件"""
    hf = heartbeat_file or Path(".heartbeat")
    hf.parent.mkdir(parents=True, exist_ok=True)

    data = {
        'pid': os.getpid(),
        'timestamp': datetime.now().isoformat(),
        'status': 'running'
    }

    with open(hf, 'w', encoding='utf-8') as f:
        json.dump(data, f, ensure_ascii=False, indent=2)

    return hf


def update_heartbeat(heartbeat_file: Optional[Path] = None) -> bool:
    """更新心跳文件"""
    if not heartbeat_file:
        heartbeat_file = Path(".heartbeat")

    try:
        data = {
            'pid': os.getpid(),
            'timestamp': datetime.now().isoformat(),
            'status': 'running'
        }

        with open(heartbeat_file, 'w', encoding='utf-8') as f:
            json.dump(data, f, ensure_ascii=False, indent=2)

        return True
    except Exception as e:
        logger.error(f"更新心跳失败: {e}")
        return False


def heartbeat_thread(
    heartbeat_file: Optional[Path] = None,
    interval: float = 30.0,
    shutdown_event: Optional[threading.Event] = None
) -> None:
    """
    心跳线程函数 - 在主进程中运行

    Args:
        heartbeat_file: 心跳文件路径
        interval: 心跳间隔（秒）
        shutdown_event: 关闭事件
    """
    while not shutdown_event or not shutdown_event.is_set():
        if update_heartbeat(heartbeat_file):
            logger.debug(f"心跳已记录 ({interval}s)")
        else:
            logger.warning("心跳记录失败")

        # 等待间隔时间（使用可中断的等待）
        if shutdown_event:
            shutdown_event.wait(interval)
        else:
            time.sleep(interval)


def start_heartbeat_service(
    heartbeat_file: Optional[Path] = None,
    interval: float = 30.0
) -> threading.Event:
    """
    启动心跳服务（在主进程中调用）

    Args:
        heartbeat_file: 心跳文件路径
        interval: 心跳间隔（秒）

    Returns:
        关闭事件，用于优雅停止
    """
    shutdown_event = threading.Event()

    thread = threading.Thread(
        target=heartbeat_thread,
        args=(heartbeat_file, interval, shutdown_event),
        daemon=True,
        name="HeartbeatService"
    )
    thread.start()

    # 立即写入第一心跳
    create_heartbeat_file(heartbeat_file)

    logger.info(f"心跳服务已启动 (PID: {os.getpid()}, 间隔: {interval}s)")
    return shutdown_event


def register_signal_handlers(
    watchdog: Optional[Watchdog] = None,
    shutdown_event: Optional[threading.Event] = None
) -> None:
    """注册信号处理器"""
    def signal_handler(signum, frame):
        sig_name = signal.Signals(signum).name if hasattr(signal, 'Signals') else f"SIGNAL_{signum}"
        logger.info(f"收到信号: {sig_name}")

        if shutdown_event:
            shutdown_event.set()

        if watchdog:
            watchdog.stop()

        # 优雅退出
        sys.exit(0)

    signal.signal(signal.SIGINT, signal_handler)
    signal.signal(signal.SIGTERM, signal_handler)

    # Windows 特殊信号
    if sys.platform == 'win32':
        try:
            signal.signal(signal.SIGBREAK, signal_handler)
        except AttributeError:
            pass


def start_watchdog_for_script(
    script_path: str,
    args: Optional[List[str]] = None,
    heartbeat_interval: float = 30.0,
    restart_delay: float = 3.0,
    max_restarts: int = 10
) -> int:
    """
    为指定脚本启动看门狗

    Args:
        script_path: 脚本路径
        args: 脚本参数
        heartbeat_interval: 心跳间隔（秒）
        restart_delay: 重启延迟（秒）
        max_restarts: 最大重启次数

    Returns:
        主进程退出码
    """
    watchdog = Watchdog(
        main_script=script_path,
        args=args,
        heartbeat_interval=heartbeat_interval,
        restart_delay=restart_delay,
        max_restarts=max_restarts
    )

    # 注册信号处理器
    shutdown_event = threading.Event()
    register_signal_handlers(watchdog, shutdown_event)

    return watchdog.start()


