# Bili-fei 工具函数

"""
工具函数模块
- 通用辅助函数
- 文件操作
- 处理进度追踪
"""

import os
import re
import time
import hashlib
import threading
from pathlib import Path
from typing import Optional, List, Callable, Any
from concurrent.futures import ThreadPoolExecutor, as_completed
import functools

from tqdm import tqdm


def sanitize_filename(filename: str, max_length: int = 200) -> str:
    """
    清理文件名中的非法字符

    Args:
        filename: 原始文件名
        max_length: 最大长度

    Returns:
        清理后的文件名
    """
    # 移除或替换非法字符
    invalid_chars = r'[<>:"/\\|?*\x00-\x1f]'
    cleaned = re.sub(invalid_chars, '_', filename)

    # 限制长度
    if len(cleaned) > max_length:
        # 保留扩展名
        ext = Path(cleaned).suffix
        name = Path(cleaned).stem
        cleaned = name[:max_length - len(ext)] + ext

    return cleaned.strip()


def format_size(size_bytes: int) -> str:
    """格式化字节数为可读格式"""
    for unit in ['B', 'KB', 'MB', 'GB', 'TB']:
        if size_bytes < 1024:
            return f"{size_bytes:.2f} {unit}"
        size_bytes /= 1024
    return f"{size_bytes:.2f} PB"


def calculate_md5(file_path: Path) -> str:
    """计算文件的 MD5 哈希值"""
    hash_md5 = hashlib.md5()
    with open(file_path, 'rb') as f:
        for chunk in iter(lambda: f.read(8192), b""):
            hash_md5.update(chunk)
    return hash_md5.hexdigest()


def ensure_directory(path: Path) -> Path:
    """确保目录存在，不存在则创建"""
    path.mkdir(parents=True, exist_ok=True)
    return path


def find_file(directory: Path, pattern: str, newest: bool = True) -> Optional[Path]:
    """
    在目录中查找匹配模式的文件

    Args:
        directory: 搜索目录
        pattern: 文件名模式
        newest: 是否返回最新文件

    Returns:
        匹配的文件路径，或 None
    """
    files = list(directory.glob(pattern))
    if not files:
        return None

    if newest:
        return max(files, key=lambda f: f.stat().st_mtime)
    return min(files, key=lambda f: f.stat().st_mtime)


def get_file_size(file_path: Path) -> int:
    """获取文件大小（字节）"""
    try:
        return file_path.stat().st_size
    except (OSError, FileNotFoundError):
        return 0


def format_duration(seconds: float) -> str:
    """格式化秒数为可读格式"""
    seconds = int(seconds)
    hours = seconds // 3600
    minutes = (seconds % 3600) // 60
    secs = seconds % 60

    if hours > 0:
        return f"{hours}h {minutes}m {secs}s"
    elif minutes > 0:
        return f"{minutes}m {secs}s"
    else:
        return f"{secs}s"


def retry(
    max_attempts: int = 3,
    delay: float = 1.0,
    backoff: float = 2.0,
    exceptions: tuple = (Exception,)
) -> Callable:
    """
    重试装饰器

    Args:
        max_attempts: 最大重试次数
        delay: 初始延迟秒数
        backoff: 延迟倍率
        exceptions: 需要重试的异常类型

    Returns:
        装饰器函数
    """
    def decorator(func: Callable) -> Callable:
        @functools.wraps(func)
        def wrapper(*args, **kwargs):
            last_exception = None
            current_delay = delay

            for attempt in range(max_attempts):
                try:
                    return func(*args, **kwargs)
                except exceptions as e:
                    last_exception = e
                    if attempt < max_attempts - 1:
                        time.sleep(current_delay)
                        current_delay *= backoff
                    else:
                        break

            raise last_exception
        return wrapper
    return decorator


def safe_execute(func: Callable, *args, default=None, **kwargs):
    """
    安全执行函数，捕获异常返回默认值

    Args:
        func: 函数
        *args: 参数
        default: 异常时返回的默认值
        **kwargs: 关键字参数

    Returns:
        函数执行结果或默认值
    """
    try:
        return func(*args, **kwargs)
    except Exception as e:
        return default


def download_with_progress(
    url: str,
    output_path: Path,
    session = None,
    chunk_size: int = 1024 * 1024
) -> bool:
    """
    带进度条的下载函数

    Args:
        url: 下载链接
        output_path: 输出路径
        session: requests.Session（可选）
        chunk_size: 分块大小

    Returns:
        是否成功
    """
    import requests

    try:
        response = requests.get(url, stream=True, timeout=30)
        total_size = int(response.headers.get('content-length', 0))

        with open(output_path, 'wb') as f:
            with tqdm(
                total=total_size,
                unit='B',
                unit_scale=True,
                desc=output_path.name,
                dynamic_ncols=True
            ) as pbar:
                for chunk in response.iter_content(chunk_size=chunk_size):
                    if chunk:
                        f.write(chunk)
                        pbar.update(len(chunk))

        return True
    except Exception as e:
        output_path.unlink(missing_ok=True)
        return False


def split_file(
    file_path: Path,
    max_size: int = 25 * 1024 * 1024,  # 25MB
    output_dir: Optional[Path] = None
) -> List[Path]:
    """
    分割大文件

    Args:
        file_path: 文件路径
        max_size: 最大分块大小
        output_dir: 输出目录

    Returns:
        分割后的文件路径列表
    """
    if output_dir is None:
        output_dir = file_path.parent

    file_size = file_path.stat().st_size
    if file_size <= max_size:
        return [file_path]

    chunks = []
    chunk_num = 0

    with open(file_path, 'rb') as f:
        while True:
            chunk_data = f.read(max_size)
            if not chunk_data:
                break

            chunk_path = output_dir / f"{file_path.stem}_{chunk_num}{file_path.suffix}"
            with open(chunk_path, 'wb') as cf:
                cf.write(chunk_data)

            chunks.append(chunk_path)
            chunk_num += 1

    return chunks


class RateLimiter:
    """限流器"""

    def __init__(self, max_calls: int, period: float = 1.0):
        self.max_calls = max_calls
        self.period = period
        self.calls = []
        self._lock = threading.Lock()

    def acquire(self):
        """获取令牌"""
        while True:
            with self._lock:
                now = time.time()
                self.calls = [t for t in self.calls if now - t < self.period]

                if len(self.calls) < self.max_calls:
                    self.calls.append(now)
                    return True

                sleep_time = self.period - (now - self.calls[0])

            if sleep_time > 0:
                time.sleep(sleep_time)


# 进度回调类型
ProgressCallback = Callable[[float, float], None]


def with_progress(progress_cb: Optional[ProgressCallback] = None):
    """
    添加进度回调的装饰器
    """
    def decorator(func: Callable) -> Callable:
        @functools.wraps(func)
        def wrapper(*args, **kwargs):
            result = func(*args, **kwargs)
            if progress_cb:
                progress_cb(100, 100)  # 完成
            return result
        return wrapper
    return decorator
