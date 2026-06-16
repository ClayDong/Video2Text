# Bili-fei 日志管理模块

"""
日志管理模块
- 统一日志格式
- 支持文件和控制台输出
- 旋转日志文件
"""

import logging
import os
from pathlib import Path
from logging.handlers import RotatingFileHandler, TimedRotatingFileHandler
from typing import Optional

# 颜色代码
class ColoredFormatter(logging.Formatter):
    """支持颜色的日志格式化器"""
    COLORS = {
        'DEBUG': '\033[36m',    # 青色
        'INFO': '\033[32m',     # 绿色
        'WARNING': '\033[33m',  # 黄色
        'ERROR': '\033[31m',    # 红色
        'CRITICAL': '\033[35m', # 紫色
    }
    RESET = '\033[0m'

    def __init__(self, fmt: str = None, datefmt: str = None, use_color: bool = True):
        super().__init__(fmt, datefmt)
        self.use_color = use_color

    def format(self, record):
        if self.use_color and record.levelname in self.COLORS:
            record.levelname = f"{self.COLORS[record.levelname]}{record.levelname}{self.RESET}"
        return super().format(record)


def setup_logger(
    name: str = "bili2fei",
    log_level: str = "INFO",
    log_dir: Optional[Path] = None,
    log_file: Optional[str] = None,
    use_color: bool = True,
    max_bytes: int = 10 * 1024 * 1024,  # 10MB
    backup_count: int = 5
) -> logging.Logger:
    """
    设置日志记录器

    Args:
        name: 日志名称
        log_level: 日志级别
        log_dir: 日志目录
        log_file: 日志文件名
        use_color: 是否使用颜色
        max_bytes: 单个日志文件最大大小
        backup_count: 保留的日志文件数量

    Returns:
        配置好的 Logger 实例
    """
    logger = logging.getLogger(name)
    logger.setLevel(getattr(logging, log_level.upper(), logging.INFO))

    # 移除已有处理器
    logger.handlers.clear()

    # 日志格式
    format_str = "%(asctime)s | %(levelname)-8s | %(name)s | %(message)s"
    datefmt = "%Y-%m-%d %H:%M:%S"

    # 控制台输出
    console_handler = logging.StreamHandler()
    console_handler.setLevel(getattr(logging, log_level.upper(), logging.INFO))
    console_handler.setFormatter(ColoredFormatter(format_str, datefmt, use_color))
    logger.addHandler(console_handler)

    # 文件输出
    if log_dir:
        Path(log_dir).mkdir(parents=True, exist_ok=True)

        if log_file is None:
            log_file = "bili2fei.log"

        # 旋转日志文件
        file_handler = RotatingFileHandler(
            Path(log_dir) / log_file,
            maxBytes=max_bytes,
            backupCount=backup_count,
            encoding='utf-8'
        )
        file_handler.setLevel(getattr(logging, log_level.upper(), logging.INFO))
        file_handler.setFormatter(logging.Formatter(format_str, datefmt))
        logger.addHandler(file_handler)

        # 按天滚动的日志
        daily_handler = TimedRotatingFileHandler(
            Path(log_dir) / "bili2fei_daily.log",
            when='midnight',
            interval=1,
            backupCount=7,
            encoding='utf-8'
        )
        daily_handler.setLevel(logging.DEBUG)
        daily_handler.setFormatter(logging.Formatter(format_str, datefmt))
        logger.addHandler(daily_handler)

    return logger


def get_logger(name: str = "bili2fei") -> logging.Logger:
    """获取日志记录器"""
    return logging.getLogger(name)


# 全局日志实例
_global_logger: Optional[logging.Logger] = None


def get_global_logger() -> logging.Logger:
    """获取全局日志实例"""
    global _global_logger
    if _global_logger is None:
        log_level = os.environ.get("LOG_LEVEL", "INFO")
        log_dir = os.environ.get("LOG_DIR", "logs")
        _global_logger = setup_logger(log_level=log_level, log_dir=log_dir)
    return _global_logger
