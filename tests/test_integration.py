#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Bili-fei 集成测试
使用真实 B 站视频测试完整流程
"""

import sys
import unittest
import shutil
from pathlib import Path
import subprocess

sys.path.insert(0, str(Path(__file__).parent.parent))

from bili2fei.main import BiliFeiProcessor
from bili2fei.config import Config


class TestIntegration(unittest.TestCase):
    """集成测试"""

    @classmethod
    def setUpClass(cls):
        """设置测试环境"""
        cls.config = Config.from_env()
        cls.config.output_dir = Path("output_test")
        cls.config.log_dir = Path("logs_test")
        cls.config.whisper_model = "tiny"  # 使用最小模型加速测试
        cls.config.keep_video = False
        cls.config.keep_audio = False
