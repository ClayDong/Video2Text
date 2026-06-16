#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Bili-fei 基础测试
"""

import sys
import unittest
import shutil
import subprocess
from pathlib import Path

# 添加项目路径
sys.path.insert(0, str(Path(__file__).parent.parent))

from bili2fei.config import Config


class TestConfig(unittest.TestCase):
    """配置测试"""

    def test_default_config(self):
        """测试默认配置"""
        config = Config()

        self.assertEqual(config.transcribe.model, "small")
        self.assertEqual(config.transcribe.language, "zh")
        self.assertEqual(config.audio.format, "mp3")
        self.assertEqual(config.download.with_danmaku, False)
        self.assertEqual(config.audio.crop_silence, True)
