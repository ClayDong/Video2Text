# Bili-fei 错误处理和重试模块

"""
错误处理和重试模块
- 自定义异常类
- 重试装饰器
- 限流器
- 断点续传支持
- 资源清理
"""

import os
import sys
import time
import signal
import functools
import json
from pathlib import Path
from typing import Optional, Callable, Any, TypeVar, Tuple, List
from contextlib import contextmanager
from dataclasses import dataclass
from enum import Enum

from bili2fei.config import Config, get_global_config
from bili2fei.log_manager import get_global_logger
from bili2fei.utils import RateLimiter as _RateLimiter


logger = get_global_logger()
config = get_global_config()


# ==================== 异常类 ====================

class BiliFeiError(Exception):
    """Bili-fei 基础异常"""
    pass


class DownloadError(BiliFeiError):
    """下载异常"""
    pass


class AudioExtractionError(BiliFeiError):
    """音频提取异常"""
    pass


class TranscriptionError(BiliFeiError):
    """转写异常"""
    pass


class FeishuError(BiliFeiError):
    """飞书 API 异常"""
    pass


class ValidationError(BiliFeiError):
    """验证异常"""
    pass


class ConfigurationError(BiliFeiError):
    """配置异常"""
    pass


class ResourceError(BiliFeiError):
    """资源异常（磁盘、内存等）"""
    pass


# ==================== 限流器 ====================

RateLimiter = _RateLimiter


class ContextRateLimiter:
    """上下文管理的限流器"""

    def __init__(self, max_calls: int = 10, period: float = 1.0):
        self.limiter = RateLimiter(max_calls, period)

    def __enter__(self):
        self.limiter.acquire()
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        return False  # 不抑制异常


# ==================== 重试机制 ====================

class RetryPolicy:
    """重试策略"""

    def __init__(
        self,
        max_attempts: int = 3,
        base_delay: float = 1.0,
        max_delay: float = 60.0,
        backoff_multiplier: float = 2.0,
        retry_exceptions: Tuple[type, ...] = (Exception,),
        on_retry: Optional[Callable[[int, Exception, float], None]] = None
    ):
        self.max_attempts = max_attempts
        self.base_delay = base_delay
        self.max_delay = max_delay
        self.backoff_multiplier = backoff_multiplier
        self.retry_exceptions = retry_exceptions
        self.on_retry = on_retry

    def calculate_delay(self, attempt: int) -> float:
        """计算延迟时间（指数退避）"""
        delay = self.base_delay * (self.backoff_multiplier ** attempt)
        return min(delay, self.max_delay)

    def should_retry(self, attempt: int, exception: Exception) -> bool:
        """判断是否应该重试"""
        if attempt >= self.max_attempts:
            return False
        return isinstance(exception, self.retry_exceptions)


def retry_with_policy(
    policy: Optional[RetryPolicy] = None,
    fallback: Optional[Any] = None
) -> Callable:
    """
    带策略的重试装饰器

    Args:
        policy: 重试策略
        fallback: 失败时的回退值

    Returns:
        装饰器函数
    """
    if policy is None:
        policy = RetryPolicy()

    def decorator(func: Callable) -> Callable:
        @functools.wraps(func)
        def wrapper(*args, **kwargs):
            last_exception = None
            attempt = 0

            while attempt < policy.max_attempts:
                try:
                    return func(*args, **kwargs)
                except policy.retry_exceptions as e:
                    last_exception = e
                    attempt += 1

                    if not policy.should_retry(attempt, e):
                        break

                    delay = policy.calculate_delay(attempt - 1)

                    if policy.on_retry:
                        policy.on_retry(attempt, e, delay)

                    logger.warning(
                        f"重试 {attempt}/{policy.max_attempts}: "
                        f"{func.__name__} 失败，{delay:.1f}s 后重试: {e}"
                    )

                    time.sleep(delay)

            # 达到最大重试次数
            logger.error(
                f"{func.__name__} 失败: 达到最大重试次数 ({policy.max_attempts})"
            )

            if fallback is not None:
                if callable(fallback):
                    return fallback(*args, **kwargs)
                return fallback

            raise last_exception

        return wrapper
    return decorator


def retry_decorator(
    max_attempts: int = 3,
    base_delay: float = 1.0,
    backoff: float = 2.0,
    exceptions: Tuple[type, ...] = (Exception,)
) -> Callable:
    """
    简单重试装饰器

    Args:
        max_attempts: 最大重试次数
        base_delay: 初始延迟
        backoff: 延迟倍率
        exceptions: 需要重试的异常类型

    Returns:
        装饰器函数
    """
    return retry_with_policy(
        policy=RetryPolicy(
            max_attempts=max_attempts,
            base_delay=base_delay,
            backoff_multiplier=backoff,
            retry_exceptions=exceptions
        )
    )


# ==================== 断点续传 ====================

class Checkpoint:
    """断点信息"""

    def __init__(self, path: Path):
        self.path = path
        self.data: dict = {}
        self._loaded = False

    def load(self) -> None:
        """加载断点"""
        if self.path.exists():
            try:
                with open(self.path, 'r', encoding='utf-8') as f:
                    self.data = json.load(f)
                self._loaded = True
            except Exception as e:
                logger.warning(f"加载断点失败: {e}")
                self.data = {}

    def save(self) -> None:
        """保存断点"""
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with open(self.path, 'w', encoding='utf-8') as f:
                json.dump(self.data, f, ensure_ascii=False, indent=2)
        except Exception as e:
            logger.error(f"保存断点失败: {e}")

    def get(self, key: str, default=None):
        """获取断点值"""
        return self.data.get(key, default)

    def set(self, key: str, value: Any) -> None:
        """设置断点值"""
        self.data[key] = value
        self.save()

    def remove(self) -> None:
        """删除断点"""
        if self.path.exists():
            self.path.unlink()


class BreakpointResume:
    """断点续传支持"""

    def __init__(self, checkpoint_dir: Path, task_id: str):
        self.checkpoint_dir = checkpoint_dir
        self.task_id = task_id
        self.checkpoint_path = checkpoint_dir / f"{task_id}.json"
        self.checkpoint = Checkpoint(self.checkpoint_path)
        self.enabled = True

    def load(self) -> dict:
        """加载断点"""
        self.checkpoint.load()
        return self.checkpoint.data

    def save(self, data: dict) -> None:
        """保存断点"""
        self.checkpoint.data.update(data)
        self.checkpoint.save()

    def get_progress(self, key: str = "progress") -> int:
        """获取进度"""
        self.checkpoint.load()
        return self.checkpoint.get(key, 0)

    def set_progress(self, progress: int) -> None:
        """设置进度"""
        self.checkpoint.set("progress", progress)

    def mark_complete(self) -> None:
        """标记完成"""
        self.checkpoint.set("status", "completed")
        self.checkpoint.set("completed_at", time.strftime("%Y-%m-%d %H:%M:%S"))

    def reset(self) -> None:
        """重置断点"""
        self.checkpoint.remove()

    def is_completed(self) -> bool:
        """检查是否已完成"""
        self.checkpoint.load()
        return self.checkpoint.get("status") == "completed"

    @contextmanager
    def process(self, name: str):
        """断点处理上下文"""
        self.checkpoint.load()

        if self.is_completed():
            logger.info(f"任务 {name} 已完成，跳过")
            yield None
            return

        try:
            # 保存开始状态
            self.checkpoint.set("status", "running")
            self.checkpoint.set("started_at", time.strftime("%Y-%m-%d %H:%M:%S"))
            self.checkpoint.set("task", name)

            yield self.checkpoint.data

            # 标记完成
            self.mark_complete()
            logger.info(f"任务 {name} 完成")

        except Exception as e:
            self.checkpoint.set("status", "failed")
            self.checkpoint.set("error", str(e))
            raise


# ==================== 资源清理 ====================

class ResourceManager:
    """资源管理器 - 统一清理资源"""

    def __init__(self, temp_dir: Optional[Path] = None):
        self.temp_dir = temp_dir or Path("temp")
        self.files_to_clean: List[Path] = []
        self.cleaned = False

    def register_file(self, path: Path) -> None:
        """注册文件供清理"""
        self.files_to_clean.append(path)

    def register_directory(self, path: Path) -> None:
        """注册目录供清理"""
        self.files_to_clean.append(path)

    def cleanup(self) -> int:
        """清理注册的资源"""
        if self.cleaned:
            return 0

        count = 0
        for path in self.files_to_clean:
            try:
                if path.exists():
                    if path.is_file():
                        path.unlink()
                        count += 1
                        logger.debug(f"清理文件: {path}")
                    elif path.is_dir():
                        import shutil
                        shutil.rmtree(path)
                        count += 1
                        logger.debug(f"清理目录: {path}")
            except Exception as e:
                logger.warning(f"清理失败 {path}: {e}")

        self.cleaned = True
        return count

    @contextmanager
    def temp_file(self, suffix: str = "") -> Path:
        """临时文件上下文（自动清理）"""
        import tempfile
        temp_file = tempfile.NamedTemporaryFile(
            suffix=suffix,
            delete=False,
            dir=self.temp_dir
        )
        temp_file.close()

        self.register_file(Path(temp_file.name))

        try:
            yield Path(temp_file.name)
        finally:
            pass  # 由 cleanup 处理

    @contextmanager
    def temp_directory(self) -> Path:
        """临时目录上下文（自动清理）"""
        temp_dir = tempfile.mkdtemp(dir=self.temp_dir)
        self.register_directory(Path(temp_dir))

        try:
            yield Path(temp_dir)
        finally:
            pass  # 由 cleanup 处理


# ==================== 错误恢复 ====================

class ErrorRecovery:
    """错误恢复工具"""

    @staticmethod
    def safe_remove(path: Path, missing_ok: bool = True) -> bool:
        """安全删除文件"""
        try:
            if path.exists():
                path.unlink()
                return True
            return missing_ok
        except Exception as e:
            logger.warning(f"删除失败 {path}: {e}")
            return False

    @staticmethod
    def safe_rename(src: Path, dst: Path) -> bool:
        """安全重命名文件"""
        try:
            src.rename(dst)
            return True
        except Exception as e:
            logger.warning(f"重命名失败 {src} -> {dst}: {e}")
            # 尝试复制+删除
            try:
                import shutil
                shutil.copy2(src, dst)
                src.unlink()
                return True
            except Exception as e2:
                logger.error(f"重命名失败: {e2}")
                return False

    @staticmethod
    def check_disk_space(path: Path, required_mb: int) -> bool:
        """检查磁盘空间"""
        try:
            if os.name == 'nt':
                import ctypes
                free_bytes = ctypes.c_ulonglong(0)
                ctypes.windll.kernel32.GetDiskFreeSpaceExW(
                    ctypes.c_wchar_p(str(path.resolve().drive + "\\") if hasattr(path, 'drive') else str(path)),
                    None, None, ctypes.pointer(free_bytes)
                )
                available_mb = free_bytes.value / (1024 * 1024)
            else:
                stat = path.statvfs()
                available_mb = (stat.f_bavail * stat.f_frsize) / (1024 * 1024)
            return available_mb >= required_mb
        except Exception:
            return True


# ==================== 上下文管理 ====================

@contextmanager
def error_context(task_name: str):
    """错误处理上下文"""
    logger.info(f"开始: {task_name}")

    try:
        yield
        logger.info(f"完成: {task_name}")
    except Exception as e:
        logger.error(f"{task_name} 失败: {e}")
        raise


@contextmanager
def cleanup_on_error(*resources):
    """错误时清理资源"""
    try:
        yield
    except Exception as e:
        for resource in resources:
            if hasattr(resource, 'cleanup'):
                resource.cleanup()
        raise


# ==================== 信号处理 ====================

class GracefulKiller:
    """优雅退出处理"""

    def __init__(self):
        self.kill_now = False
        self.signals = {
            signal.SIGINT: self._signal_handler,
            signal.SIGTERM: self._signal_handler
        }

    def _signal_handler(self, signum, frame):
        self.kill_now = True
        logger.warning(f"收到信号 {signum}，正在优雅退出...")

    def __enter__(self):
        for sig, handler in self.signals.items():
            signal.signal(sig, handler)
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        # 恢复默认信号处理
        for sig in self.signals:
            signal.signal(sig, signal.SIG_DFL)

    def check(self):
        """检查是否需要退出"""
        if self.kill_now:
            raise KeyboardInterrupt("优雅退出请求")


# ==================== 配置验证 ====================

class ConfigValidator:
    """配置验证器"""

    def __init__(self, config: Config):
        self.config = config

    def validate(self) -> List[str]:
        """验证配置"""
        errors = []

        # 验证转写模式
        if self.config.transcribe.mode not in ["local", "groq", "openai"]:
            errors.append(f"无效的转写模式: {self.config.transcribe.mode}")

        # 验证 API key
        if self.config.transcribe.mode == "groq" and not self.config.groq_api_key:
            errors.append("Groq 模式需要设置 GROQ_API_KEY")

        if self.config.transcribe.mode == "openai" and not self.config.openai_api_key:
            errors.append("OpenAI 模式需要设置 OPENAI_API_KEY")

        # 验证文件路径
        if self.config.system.output_dir:
            output_path = Path(self.config.system.output_dir)
            if not output_path.exists():
                try:
                    output_path.mkdir(parents=True, exist_ok=True)
                except Exception as e:
                    errors.append(f"无法创建输出目录: {e}")

        return errors

    def validate_or_raise(self) -> None:
        """验证配置，失败则抛出异常"""
        errors = self.validate()
        if errors:
            raise ConfigurationError("配置验证失败:\n" + "\n".join(f"- {e}" for e in errors))


