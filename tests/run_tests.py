#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Bili-fei 测试运行器

用法:
    python run_tests.py                # 运行所有测试
    python run_tests.py -v             # 详细模式
    python run_tests.py --unit         # 仅运行单元测试
    python run_tests.py --integration  # 仅运行集成测试
"""

import sys
import os
import subprocess
import argparse
from pathlib import Path

# 添加 src 目录
tests_dir = Path(__file__).parent
src_dir = tests_dir.parent / "src"

if str(src_dir) not in sys.path:
    sys.path.insert(0, str(src_dir))


def run_unittest(verbosity=1):
    """运行 unittest 测试"""
    import unittest

    # 加载所有测试
    loader = unittest.TestLoader()
    suite = unittest.TestSuite()

    # 测试文件
    test_files = [
        "test_unit",
        "test_integration"
    ]

    for test_file in test_files:
        try:
            module = __import__(test_file, fromlist=[''])
            suite.addTests(loader.loadTestsFromModule(module))
            print(f"✓ 加载测试模块: {test_file}")
        except Exception as e:
            print(f"✗ 加载测试失败: {test_file}: {e}")

    # 运行测试
    runner = unittest.TextTestRunner(verbosity=verbosity)
    result = runner.run(suite)

    return result.wasSuccessful()


def run_pytest(verbosity=2):
    """运行 pytest 测试"""
    try:
        import pytest
        result = subprocess.run(
            [sys.executable, '-m', 'pytest', '-v', '--tb=short'],
            cwd=str(tests_dir)
        )
        return result.returncode == 0
    except ImportError:
        print("pytest 未安装，使用 unittest...")
        return run_unittest(verbosity)


def run_coverage():
    """运行覆盖率报告"""
    try:
        import coverage
        cov = coverage.Coverage()
        cov.start()

        # 运行测试
        success = run_pytest()

        cov.stop()
        cov.save()

        # 报告
        cov.report()
        cov.html_report()

        print(f"\n覆盖率报告已生成到: {tests_dir}/htmlcov/index.html")
        return success

    except ImportError:
        print("coverage 未安装")
        return run_pytest()


def main():
    parser = argparse.ArgumentParser(
        description='Bili-fei 测试运行器'
    )
    parser.add_argument(
        '-v', '--verbose',
        action='store_true',
        help='详细模式'
    )
    parser.add_argument(
        '--unit',
        action='store_true',
        help='仅运行单元测试'
    )
    parser.add_argument(
        '--integration',
        action='store_true',
        help='仅运行集成测试'
    )
    parser.add_argument(
        '--coverage',
        action='store_true',
        help='生成覆盖率报告'
    )
    parser.add_argument(
        '--pytest',
        action='store_true',
        help='使用 pytest'
    )

    args = parser.parse_args()

    print("=" * 60)
    print("Bili-fei 测试运行器")
    print("=" * 60)

    if args.coverage:
        success = run_coverage()
    elif args.pytest:
        success = run_pytest(verbosity=2 if args.verbose else 1)
    elif args.unit:
        success = run_unittest(verbosity=2 if args.verbose else 1)
    else:
        success = run_pytest(verbosity=2 if args.verbose else 1)

    print("\n" + "=" * 60)
    if success:
        print("✓ 所有测试通过!")
        return 0
    else:
        print("✗ 部分测试失败")
        return 1


if __name__ == '__main__':
    sys.exit(main())
