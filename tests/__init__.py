# Bili-fei - B 站视频转飞书文档
# 单元测试适配器

"""
支持 pytest 和 unittest 的测试运行器
"""

import sys
import os

# 添加 src 目录
src_dir = os.path.join(os.path.dirname(__file__), '..', 'src')
if src_dir not in sys.path:
    sys.path.insert(0, src_dir)
