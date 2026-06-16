# Bili-fei 单元测试

"""
单元测试模块
- 配置测试
- 工具函数测试
- 错误处理测试
- 重试机制测试
"""

import os
import sys
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch, MagicMock, PropertyMock
import time

# 添加 src 目录到路径
sys.path.insert(0, str(Path(__file__).parent.parent / "src"))

from bili2fei.config import Config, DownloadConfig, AudioConfig, TranscribeConfig, FeishuConfig, SystemConfig
from bili2fei.utils import (
    sanitize_filename,
    format_size,
    calculate_md5,
    ensure_directory,
    find_file,
    format_duration,
    RateLimiter,
    download_with_progress,
    split_file
)
from bili2fei.error import (
    RateLimiter,
    RetryPolicy,
    Checkpoint,
    ConfigValidator,
    BiliFeiError,
    ConfigurationError
)


class TestConfig(unittest.TestCase):
    """配置测试"""

    def setUp(self):
        """测试前设置"""
        self.env_patcher = patch.dict(os.environ, {
            "GROQ_API_KEY": "test_groq_key",
            "FEISHU_APP_ID": "test_app_id",
            "FEISHU_APP_SECRET": "test_app_secret"
        })
        self.env_patcher.start()

    def tearDown(self):
        """测试后清理"""
        self.env_patcher.stop()

    def test_default_config(self):
        """测试默认配置"""
        config = Config()
        self.assertIsNotNone(config.download)
        self.assertIsNotNone(config.audio)
        self.assertIsNotNone(config.transcribe)
        self.assertIsNotNone(config.feishu)
        self.assertIsNotNone(config.system)

    def test_download_config(self):
        """测试下载配置"""
        config = Config()
        self.assertEqual(config.download.quality, "best")
        self.assertEqual(config.download.max_connections, 8)

    def test_audio_config(self):
        """测试音频配置"""
        config = Config()
        self.assertEqual(config.audio.format, "mp3")
        self.assertEqual(config.audio.bitrate, "128k")

    def test_transcribe_config(self):
        """测试转写配置"""
        config = Config()
        self.assertEqual(config.transcribe.mode, "local")
        self.assertEqual(config.transcribe.language, "zh")

    def test_load_from_env(self):
        """测试从环境变量加载"""
        config = Config.load_from_env()
        self.assertEqual(config.groq_api_key, "test_groq_key")
        self.assertEqual(config.feishu.app_id, "test_app_id")


class TestUtils(unittest.TestCase):
    """工具函数测试"""

    def test_sanitize_filename(self):
        """测试文件名清理"""
        # 测试非法字符替换
        result = sanitize_filename('test:file"name.mp4')
        self.assertNotIn(":", result)
        self.assertNotIn('"', result)
        self.assertEqual(result, 'test_file_name.mp4')

        # 测试空格保留（sanitize_filename 不处理空格）
        result = sanitize_filename('test file.mp4')
        self.assertEqual(result, 'test file.mp4')

    def test_format_size(self):
        """测试格式化大小"""
        self.assertEqual(format_size(1024), "1.00 KB")
        self.assertEqual(format_size(1024 * 1024), "1.00 MB")
        self.assertEqual(format_size(1024 * 1024 * 1024), "1.00 GB")

    def test_calculate_md5(self):
        """测试 MD5 计算"""
        with tempfile.NamedTemporaryFile(delete=False) as f:
            f.write(b"test content")
            temp_path = Path(f.name)

        try:
            md5 = calculate_md5(temp_path)
            self.assertEqual(len(md5), 32)  # MD5 是 32 个字符
            # 验证 MD5 是有效的十六进制字符串
            self.assertTrue(all(c in '0123456789abcdef' for c in md5))
        finally:
            temp_path.unlink()

    def test_ensure_directory(self):
        """测试目录创建"""
        with tempfile.TemporaryDirectory() as tmpdir:
            dir_path = Path(tmpdir) / "test" / "nested"
            result = ensure_directory(dir_path)
            self.assertTrue(result.exists())
            self.assertTrue(result.is_dir())

    def test_format_duration(self):
        """测试格式化时长"""
        self.assertEqual(format_duration(60), "1m 0s")
        self.assertEqual(format_duration(3600), "1h 0m 0s")
        self.assertEqual(format_duration(3661), "1h 1m 1s")

    def test_rate_limiter(self):
        """测试限流器"""
        limiter = RateLimiter(max_calls=5, period=1.0)

        # 应该能快速通过 5 次
        for i in range(5):
            self.assertTrue(limiter.acquire())

        # 第 6 次应该触发等待
        start = time.time()
        limiter.acquire()
        elapsed = time.time() - start
        self.assertGreaterEqual(elapsed, 0.9)  # 应该等待约 1 秒


class TestErrorHandling(unittest.TestCase):
    """错误处理测试"""

    def test_rate_limiter_exhaustion(self):
        """测试限流器耗尽"""
        limiter = RateLimiter(max_calls=2, period=0.5)

        # 消耗完额度
        limiter.acquire()
        limiter.acquire()

        # 应该触发等待
        start = time.time()
        limiter.acquire()
        elapsed = time.time() - start

        self.assertGreaterEqual(elapsed, 0.4)

    def test_checkpoint_save_load(self):
        """测试断点保存和加载"""
        with tempfile.TemporaryDirectory() as tmpdir:
            checkpoint_path = Path(tmpdir) / "checkpoint.json"
            checkpoint = Checkpoint(checkpoint_path)

            # 设置值
            checkpoint.set("progress", 50)
            checkpoint.set("status", "running")

            # 重新加载
            new_checkpoint = Checkpoint(checkpoint_path)
            new_checkpoint.load()

            self.assertEqual(new_checkpoint.get("progress"), 50)
            self.assertEqual(new_checkpoint.get("status"), "running")

    def test_config_validator(self):
        """测试配置验证"""
        config = Config()
        config.transcribe.mode = "invalid"
        validator = ConfigValidator(config)

        errors = validator.validate()
        self.assertTrue(len(errors) > 0)


class TestRetryMechanism(unittest.TestCase):
    """重试机制测试"""

    def test_retry_policy(self):
        """测试重试策略"""
        policy = RetryPolicy(
            max_attempts=3,
            base_delay=0.1,
            backoff_multiplier=2.0
        )

        # 检查延迟计算
        self.assertAlmostEqual(policy.calculate_delay(0), 0.1)
        self.assertAlmostEqual(policy.calculate_delay(1), 0.2)
        self.assertAlmostEqual(policy.calculate_delay(2), 0.4)

        # 检查重试判断
        self.assertTrue(policy.should_retry(0, Exception()))
        self.assertTrue(policy.should_retry(2, Exception()))
        self.assertFalse(policy.should_retry(3, Exception()))


class TestFileOperations(unittest.TestCase):
    """文件操作测试"""

    def test_split_file(self):
        """测试文件分割"""
        with tempfile.NamedTemporaryFile(delete=False, suffix=".txt") as f:
            # 写入 100 字节
            f.write(b"x" * 100)
            temp_path = Path(f.name)

        with tempfile.TemporaryDirectory() as tmpdir:
            output_dir = Path(tmpdir)
            chunks = split_file(temp_path, max_size=30, output_dir=output_dir)

            self.assertGreater(len(chunks), 1)

            # 验证总大小
            total_size = sum(c.stat().st_size for c in chunks)
            self.assertEqual(total_size, 100)

        temp_path.unlink()

    def test_find_file(self):
        """测试查找文件"""
        with tempfile.TemporaryDirectory() as tmpdir:
            dir_path = Path(tmpdir)

            # 创建测试文件
            (dir_path / "test_1.txt").write_text("test1")
            (dir_path / "test_2.txt").write_text("test2")

            # 查找最新文件
            result = find_file(dir_path, "test_*.txt", newest=True)
            self.assertIsNotNone(result)


if __name__ == '__main__':
    unittest.main()
