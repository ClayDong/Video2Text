#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Bili-fei - B 站视频转飞书文档
主程序入口

用法：
    python main.py <url> [选项]
    python main.py --batch <file> [选项]

示例：
    python main.py "https://www.bilibili.com/video/BV1xx411c7mD"
    python main.py --batch links.txt
    python main.py --audio-only "URL"
"""

import os
# 禁用 CUDA，避免 Windows 上 faster-whisper 卡住
os.environ["CUDA_VISIBLE_DEVICES"] = ""
# 限制线程数，避免卡住
os.environ["OMP_NUM_THREADS"] = "1"
os.environ["OPENBLAS_NUM_THREADS"] = "1"
os.environ["MKL_NUM_THREADS"] = "1"
os.environ["VECLIB_MAXIMUM_THREADS"] = "1"
os.environ["NUMEXPR_NUM_THREADS"] = "1"

import sys
import argparse
import time
import gc
import json
from pathlib import Path
from typing import Optional, Dict, List, Any
from dataclasses import dataclass
import threading

# 添加 src 目录到路径
sys.path.insert(0, str(Path(__file__).parent.parent))

from bili2fei.config import Config, get_global_config, get_config
from bili2fei.downloader import VideoDownloader, DownloadError, download_video
from bili2fei.audio import AudioProcessor, AudioExtractionError
from bili2fei.transcriber import (
    TranscriberFactory,
    TranscriptionError,
    audio_to_text,
    save_transcription,
    TranscriptionResult
)
from bili2fei.feishu import FeishuUploader, FeishuError, upload_to_feishu
from bili2fei.utils import (
    sanitize_filename,
    format_size,
    ensure_directory,
    calculate_md5
)
from bili2fei.log_manager import setup_logger, get_global_logger
from bili2fei.error import (
    BiliFeiError,
    ConfigurationError,
    ConfigValidator,
    ResourceManager,
    ResourceError,
    ErrorRecovery,
    BreakpointResume,
    GracefulKiller
)
from bili2fei.progress_tracker import ProgressTracker, get_progress_tracker, TaskProgress
from bili2fei.watchdog import (
    create_heartbeat_file,
    update_heartbeat,
    start_heartbeat_service,
    Watchdog,
    start_watchdog_for_script,
    register_signal_handlers
)

logger = get_global_logger()

# 分段转写阈值（秒）- 90 分钟
SEGMENT_THRESHOLD_SECONDS = 90 * 60
# 每段时长（秒）- 30 分钟
SEGMENT_DURATION_SECONDS = 30 * 60


@dataclass
class ProcessResult:
    """处理结果"""
    video_id: str
    video_path: Optional[Path] = None
    audio_path: Optional[Path] = None
    transcript_path: Optional[Path] = None
    feishu_doc: Optional[any] = None
    duration: float = 0.0
    errors: list = None

    def __post_init__(self):
        if self.errors is None:
            self.errors = []


class BiliFeiProcessor:
    """Bili-fei 处理器 - 核心业务逻辑"""

    def __init__(self, config: Optional[Config] = None):
        self.config = config or get_global_config()
        self._init_components()

    def _init_components(self) -> None:
        """初始化各个组件"""
        self.downloader = VideoDownloader(self.config)
        self.audio_processor = AudioProcessor(self.config)
        self._transcriber = None  # 懒加载
        self.feishu_uploader = FeishuUploader(self.config)

        # 资源管理器
        self.resource_manager = ResourceManager(
            Path(self.config.system.temp_dir)
        )

        # 检查点目录（断点续传）
        self.checkpoint_dir = Path(self.config.system.output_dir) / ".checkpoints"
        ensure_directory(self.checkpoint_dir)

        # 输出目录
        self.output_dir = Path(self.config.system.output_dir)
        ensure_directory(self.output_dir)

        # 子目录
        self.video_dir = self.output_dir / "videos"
        self.audio_dir = self.output_dir / "audio"
        self.transcript_dir = self.output_dir / "transcripts"
        self.docs_dir = self.output_dir / "docs"

        for d in [self.video_dir, self.audio_dir, self.transcript_dir, self.docs_dir]:
            ensure_directory(d)

        # 进度跟踪器
        self.progress_tracker = get_progress_tracker(
            Path(self.config.system.output_dir) / ".progress.json"
        )

        # 心跳服务控制
        self._heartbeat_shutdown: Optional[threading.Event] = None
        self._heartbeat_thread: Optional[threading.Thread] = None

        # 启动时清理上次残留的临时文件
        self._cleanup_stale_temp_files()

    def _cleanup_stale_temp_files(self) -> None:
        """清理上次运行残留的临时文件和过期的断点信息"""
        # 清理临时音频片段
        temp_chunks = self.audio_dir / "temp_chunks"
        if temp_chunks.exists():
            import shutil
            try:
                shutil.rmtree(temp_chunks)
                logger.info(f"已清理残留临时目录: {temp_chunks}")
            except Exception as e:
                logger.warning(f"清理临时目录失败: {e}")

        # 清理过期的断点信息（超过 7 天）
        if self.checkpoint_dir.exists():
            import time as _time
            now = _time.time()
            expired_count = 0
            for f in self.checkpoint_dir.glob("*.json"):
                if now - f.stat().st_mtime > 7 * 24 * 3600:
                    try:
                        f.unlink()
                        expired_count += 1
                    except Exception:
                        pass
            if expired_count:
                logger.info(f"已清理 {expired_count} 个过期断点文件")
    
    @property
    def transcriber(self):
        """懒加载转写器"""
        if self._transcriber is None:
            self._transcriber = TranscriberFactory.create_transcriber(self.config)
        return self._transcriber

    def process_video(
        self,
        url: str,
        video_id: Optional[str] = None,
        audio_only: bool = False
    ) -> ProcessResult:
        """
        处理单个视频

        Args:
            url: 视频 URL
            video_id: 视频 ID（可选，自动从 URL 提取）
            audio_only: 仅下载音频（跳过视频下载，直接获取音频）

        Returns:
            处理结果
        """
        # 磁盘空间预检查
        if not ErrorRecovery.check_disk_space(self.output_dir, 500):
            raise ResourceError(f"磁盘空间不足，需要至少 500MB 空闲空间")

        result = ProcessResult(video_id=video_id or self._extract_video_id(url))
        start_time = time.time()

        # 断点续传：检查是否已完成
        resume = BreakpointResume(self.checkpoint_dir, result.video_id)
        if resume.is_completed():
            logger.info(f"视频 {result.video_id} 已处理完成，跳过")
            # 加载旧结果
            checkpoint_data = resume.load()
            for key in ['video_path', 'audio_path', 'transcript_path']:
                val = checkpoint_data.get(key)
                if val:
                    p = Path(val)
                    if p.exists():
                        if key == 'video_path': result.video_path = p
                        elif key == 'audio_path': result.audio_path = p
                        elif key == 'transcript_path': result.transcript_path = p
            result.duration = time.time() - start_time
            return result

        try:
            transcript_file = None

            if audio_only:
                # 检查音频文件是否已下载
                audio_path = self.audio_dir / f"{result.video_id}.mp3"
                if audio_path.exists():
                    logger.info(f"音频已存在，跳过下载: {audio_path}")
                    audio_file = audio_path
                else:
                    logger.info("步骤 1/2: 下载音频")
                    audio_file = self._download_audio_only(url, result.video_id)
                result.audio_path = audio_file

                logger.info("步骤 2/2: 语音转写")
                transcript = self._transcribe_audio(audio_file)
                transcript_file = self._save_transcript(transcript, result.video_id)
                result.transcript_path = transcript_file
            else:
                # 检查视频文件是否已下载
                video_path = self.video_dir / f"{result.video_id}.mp4"
                if video_path.exists():
                    logger.info(f"视频已存在，跳过下载: {video_path}")
                    video_file = video_path
                else:
                    logger.info("步骤 1/4: 下载视频")
                    video_file = self._download_video(url, result.video_id)
                result.video_path = video_file

                # 检查音频文件是否已提取
                audio_path = self.audio_dir / f"{result.video_id}.mp3"
                if audio_path.exists():
                    logger.info(f"音频已存在，跳过提取: {audio_path}")
                    audio_file = audio_path
                else:
                    logger.info("步骤 2/4: 提取音频")
                    audio_file = self._extract_audio(video_file)
                result.audio_path = audio_file

                # 检查转写文件是否已存在
                transcript_path = self.transcript_dir / f"{result.video_id}.txt"
                if transcript_path.exists():
                    logger.info(f"转写文件已存在，跳过转写: {transcript_path}")
                    transcript_file = transcript_path
                else:
                    logger.info("步骤 3/4: 语音转写")
                    transcript = self._transcribe_audio(audio_file)
                    transcript_file = self._save_transcript(transcript, result.video_id)
                result.transcript_path = transcript_file

            if self._should_upload_feishu() and transcript_file:
                step_label = "2/2" if audio_only else "4/4"
                logger.info(f"步骤 {step_label}: 上传飞书")
                doc = self._upload_to_feishu(transcript_file, result.video_id)
                result.feishu_doc = doc

            # 断点续传：标记完成
            resume.save({
                "video_id": result.video_id,
                "video_path": str(result.video_path) if result.video_path else "",
                "audio_path": str(result.audio_path) if result.audio_path else "",
                "transcript_path": str(result.transcript_path) if result.transcript_path else ""
            })
            resume.mark_complete()

            result.duration = time.time() - start_time

            logger.info(f"✅ 视频处理完成: {result.video_id}")
            logger.info(f"总耗时: {self._format_duration(result.duration)}")

        except BiliFeiError as e:
            logger.error(f"处理失败: {e}")
            result.errors.append(str(e))
        except KeyboardInterrupt:
            logger.warning("用户中断处理")
            result.errors.append("用户中断")
        except Exception as e:
            logger.error(f"未预期的错误: {e}")
            result.errors.append(f"未知错误: {e}")

        return result

    def process_batch(
        self,
        urls_file: Path,
        output_file: Optional[Path] = None,
        audio_only: bool = False
    ) -> list:
        """
        批量处理视频

        Args:
            urls_file: URL 列表文件
            output_file: 结果输出文件（可选）
            audio_only: 仅下载音频

        Returns:
            处理结果列表
        """
        urls = self._read_urls_file(urls_file)

        if not urls:
            raise BiliFeiError("URL 列表为空")

        mode_label = "音频模式" if audio_only else "完整模式"
        logger.info(f"开始批量处理 ({mode_label}): {len(urls)} 个视频")

        results = []
        success_count = 0
        failed_count = 0

        for i, url in enumerate(urls, 1):
            logger.info(f"{'='*60}")
            logger.info(f"处理 {i}/{len(urls)}: {url[:80]}...")

            try:
                result = self.process_video(url, audio_only=audio_only)

                if result.feishu_doc or result.transcript_path:
                    success_count += 1
                else:
                    failed_count += 1

            except Exception as e:
                logger.error(f"处理失败: {e}")
                failed_count += 1

            results.append({
                "url": url,
                "result": result
            })

            # 批处理间的小延迟
            if i < len(urls):
                time.sleep(1)

        # 输出总结
        logger.info(f"{'='*60}")
        logger.info(f"批量处理完成")
        logger.info(f"成功: {success_count}, 失败: {failed_count}")

        # 保存结果
        if output_file:
            self._save_results(results, output_file)

        return results

    def _download_video(self, url: str, video_id: str) -> Path:
        """下载视频"""
        output_path = self.video_dir / f"{video_id}.mp4"

        # 检查是否已下载
        if output_path.exists():
            logger.info(f"视频已存在，跳过下载: {output_path}")
            return output_path

        try:
            video_path = self.downloader.download_video(
                url,
                self.video_dir
            )

            # 标准化文件名
            if video_path != output_path:
                video_path.rename(output_path)
                video_path = output_path

            return video_path

        except DownloadError as e:
            raise BiliFeiError(f"下载失败: {e}")

    def _download_audio_only(self, url: str, video_id: str) -> Path:
        """直接下载音频（不下载视频，节省时间和空间）"""
        output_path = self.audio_dir / f"{video_id}.mp3"

        if output_path.exists():
            logger.info(f"音频已存在，跳过下载: {output_path}")
            return output_path

        try:
            audio_path = self.downloader.download_audio_only(
                url,
                self.audio_dir,
                filename_template=f"{video_id}.%(ext)s"
            )

            if audio_path.suffix == '.mp3':
                return audio_path
            elif audio_path.suffix in ['.m4a', '.webm', '.wav', '.flac']:
                converted = self.audio_dir / f"{video_id}.mp3"
                try:
                    self.audio_processor.convert_audio(audio_path, converted, output_format="mp3")
                    audio_path.unlink(missing_ok=True)
                    return converted
                except Exception as e:
                    logger.warning(f"音频格式转换失败，直接使用原始文件: {e}")
                    return audio_path

            return audio_path

        except DownloadError as e:
            raise BiliFeiError(f"音频下载失败: {e}")

    def _extract_audio(self, video_file: Path) -> Path:
        """提取音频"""
        video_id = video_file.stem
        output_path = self.audio_dir / f"{video_id}.mp3"

        # 检查是否已提取
        if output_path.exists():
            logger.info(f"音频已存在，跳过提取: {output_path}")
            return output_path

        try:
            audio_path = self.audio_processor.extract_audio(
                video_file,
                output_path
            )
            return audio_path

        except AudioExtractionError as e:
            raise BiliFeiError(f"音频提取失败: {e}")

    def _transcribe_audio(self, audio_file: Path) -> any:
        """转写音频，支持长音频分段转写"""
        try:
            # 获取音频时长
            duration = self.audio_processor.get_duration(audio_file)

            # 长音频需要分段转写
            if duration > SEGMENT_THRESHOLD_SECONDS:
                logger.info(f"音频时长 {duration:.0f}s 超过阈值，将分段转写")
                return self._transcribe_audio_segmented(audio_file)

            # 短音频直接转写
            result = self.transcriber.transcribe(audio_file)
            return result

        except TranscriptionError as e:
            raise BiliFeiError(f"转写失败: {e}")

    def _transcribe_audio_segmented(self, audio_file: Path) -> TranscriptionResult:
        """
        分段转写长音频（>90分钟）

        Args:
            audio_file: 音频文件路径

        Returns:
            合并后的转写结果
        """
        logger.info(f"开始分段转写: 音频时长 {self.audio_processor.get_duration(audio_file):.0f}s")

        temp_chunks_dir = self.audio_dir / "temp_chunks"
        ensure_directory(temp_chunks_dir)

        # 分割音频为30分钟一段
        chunks = self.audio_processor.split_audio(
            audio_file,
            temp_chunks_dir,
            chunk_duration=SEGMENT_DURATION_SECONDS
        )

        logger.info(f"音频已分割为 {len(chunks)} 个片段")

        all_text_parts: List[str] = []
        total_duration = 0.0
        all_segments: List[dict] = []

        for i, chunk in enumerate(chunks):
            try:
                # 进度回调
                progress = ((i + 1) / len(chunks)) * 100
                logger.info(f"转写片段 {i + 1}/{len(chunks)}: {chunk.name}")

                # 转写单个片段
                segment_result = self.transcriber.transcribe(chunk)

                # 收集结果
                if segment_result:
                    all_text_parts.append(segment_result.text if hasattr(segment_result, 'text') else str(segment_result))

                    # 合并片段信息
                    segments = getattr(segment_result, 'segments', []) or []
                    for seg in segments:
                        # 调整时间戳（加上前面所有片段的总时长）
                        time_offset = total_duration
                        adjusted_seg = seg.copy() if isinstance(seg, dict) else dict(seg)
                        if isinstance(adjusted_seg, dict):
                            adjusted_seg['start'] = seg.get('start', 0) + time_offset
                            adjusted_seg['end'] = seg.get('end', 0) + time_offset
                        all_segments.append(adjusted_seg)

                total_duration += getattr(segment_result, 'duration', 0)

                # 立即释放片段结果的内存
                del segment_result
                gc.collect()

            except Exception as e:
                logger.error(f"片段 {i + 1} 转写失败: {e}")
                # 继续处理其他片段
                continue

            finally:
                # 清理临时片段文件
                try:
                    chunk.unlink(missing_ok=True)
                except Exception:
                    pass

        # 合并所有文本
        combined_text = "\n\n".join(all_text_parts)

        # 创建转写结果
        result = TranscriptionResult(
            text=combined_text,
            language=getattr(self.transcriber, 'config', None).transcribe.language if hasattr(self, 'transcriber') else "zh",
            duration=total_duration,
            segments=all_segments if all_segments else None
        )

        # 清理临时目录
        try:
            if temp_chunks_dir.exists():
                for f in temp_chunks_dir.glob("*.mp3"):
                    f.unlink(missing_ok=True)
                temp_chunks_dir.rmdir()
        except Exception:
            pass

        logger.info(f"分段转写完成: {len(chunks)} 个片段合并为 {len(combined_text)} 字符")

        return result

    def _save_transcript(self, result: any, video_id: str) -> Path:
        """保存转写结果"""
        output_path = self.transcript_dir / f"{video_id}.txt"

        try:
            # 直接使用文本内容创建 TranscriptionResult
            from bili2fei.transcriber import TranscriptionResult
            trans_result = TranscriptionResult(
                text=result.text if hasattr(result, 'text') else str(result),
                language=getattr(result, 'language', 'zh'),
                duration=getattr(result, 'duration', 0),
                segments=[]
            )

            save_transcription(
                trans_result,
                output_path,
                format="txt",
                with_timestamps=False
            )

            return output_path

        except Exception as e:
            raise BiliFeiError(f"保存转写结果失败: {e}")

    def _upload_to_feishu(self, transcript_file: Path, video_id: str) -> any:
        """上传到飞书"""
        try:
            doc = self.feishu_uploader.upload_transcript(
                transcript_file,
                title=f"B 站视频转写 - {video_id}"
            )
            return doc

        except FeishuError as e:
            logger.warning(f"飞书上传失败（可选步骤）: {e}")
            return None

    def _extract_video_id(self, url: str) -> str:
        """从 URL 提取视频 ID（支持合集多P）"""
        import re

        # 尝试 BV 号
        match = re.search(r'BV\w+', url)
        if match:
            bv_id = match.group()
            # 检查是否有 ?p=N 参数（合集分P）
            page_match = re.search(r'[?&]p=(\d+)', url)
            if page_match:
                return f"{bv_id}_p{page_match.group(1)}"
            return bv_id

        # 尝试 avid
        match = re.search(r'[?&]aid=(\d+)', url)
        if match:
            return f"av{match.group(1)}"

        # 使用时间戳作为备用
        return f"video_{int(time.time())}"

    def _read_urls_file(self, file_path: Path) -> list:
        """从文件读取 URL 列表"""
        if not file_path.exists():
            raise BiliFeiError(f"URL 文件不存在: {file_path}")

        urls = []
        with open(file_path, 'r', encoding='utf-8') as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith('#'):
                    urls.append(line)

        return urls

    def _should_upload_feishu(self) -> bool:
        """判断是否应该上传飞书"""
        return bool(
            self.config.feishu.app_id and
            self.config.feishu.app_secret
        )

    def _save_results(self, results: list, output_file: Path) -> None:
        """保存处理结果"""
        import json

        ensure_directory(output_file.parent)

        output = {
            "total": len(results),
            "timestamp": time.strftime("%Y-%m-%d %H:%M:%S"),
            "results": []
        }

        for item in results:
            result = item["result"]
            output["results"].append({
                "url": item["url"],
                "video_id": result.video_id,
                "video_path": str(result.video_path) if result.video_path else None,
                "audio_path": str(result.audio_path) if result.audio_path else None,
                "transcript_path": str(result.transcript_path) if result.transcript_path else None,
                "feishu_url": result.feishu_doc.url if result.feishu_doc else None,
                "errors": result.errors
            })

        with open(output_file, 'w', encoding='utf-8') as f:
            json.dump(output, f, ensure_ascii=False, indent=2)

        logger.info(f"结果已保存: {output_file}")

    def _format_duration(self, seconds: float) -> str:
        """格式化时长"""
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


def create_argument_parser() -> argparse.ArgumentParser:
    """创建命令行参数解析器"""
    parser = argparse.ArgumentParser(
        prog='bili2fei',
        description='B 站视频转飞书文档 - 自动化视频转写工具'
    )

    parser.add_argument(
        'url',
        nargs='?',
        help='B 站视频 URL 或 URL 列表文件（配合 --batch 使用）'
    )

    parser.add_argument(
        '--batch',
        '-b',
        metavar='FILE',
        help='批量处理模式，从文件读取 URL 列表'
    )

    parser.add_argument(
        '--output',
        '-o',
        metavar='DIR',
        help='输出目录'
    )

    parser.add_argument(
        '--config',
        '-c',
        metavar='FILE',
        help='配置文件路径'
    )

    parser.add_argument(
        '--audio-only',
        action='store_true',
        help='仅下载音频'
    )

    parser.add_argument(
        '--quiet',
        '-q',
        action='store_true',
        help='静默模式，减少输出'
    )

    parser.add_argument(
        '--verbose',
        '-v',
        action='store_true',
        help='详细模式，显示调试信息'
    )

    parser.add_argument(
        '--version',
        action='version',
        version='bili2fei 1.0.0'
    )

    return parser


def main(argv: Optional[list] = None) -> int:
    """主函数"""
    # 全局异常钩子：捕获所有未捕获的异常
    import sys as _sys
    def _global_excepthook(exc_type, exc_value, exc_traceback):
        import logging
        logging.critical("未捕获的全局异常", exc_info=(exc_type, exc_value, exc_traceback))
        _sys.__excepthook__(exc_type, exc_value, exc_traceback)
    _sys.excepthook = _global_excepthook

    parser = create_argument_parser()
    args = parser.parse_args(argv)

    # 检查必要参数
    if not args.url and not args.batch:
        parser.print_help()
        return 1

    # 加载配置
    try:
        if args.config:
            config = get_config(args.config)
        else:
            config = Config.load_from_env()

        # 覆盖输出目录
        if args.output:
            config.system.output_dir = args.output

        # 调整日志级别
        log_level = "ERROR" if args.quiet else ("DEBUG" if args.verbose else "INFO")
        config.system.log_level = log_level

    except Exception as e:
        print(f"配置加载失败: {e}", file=sys.stderr)
        return 1

    # 设置日志
    logger = setup_logger(
        log_level=config.system.log_level,
        log_dir=config.system.log_dir
    )

    logger.info(f"Bili-fei v1.0.0 - B 站视频转飞书文档")
    logger.info(f"配置: {config.system.output_dir}")
    logger.info(f"转写模式: {config.transcribe.mode}")
    if args.audio_only:
        logger.info(f"音频模式: 仅下载音频，跳过视频")

    try:
        processor = BiliFeiProcessor(config)

        if args.batch:
            urls_file = Path(args.batch)
            if not urls_file.exists():
                logger.error(f"URL 文件不存在: {urls_file}")
                return 1

            results = processor.process_batch(
                urls_file,
                output_file=Path(config.system.output_dir) / "results.json",
                audio_only=args.audio_only
            )

            failed = sum(1 for r in results if r["result"].errors)
            return 1 if failed else 0

        else:
            result = processor.process_video(args.url, audio_only=args.audio_only)

            if result.errors:
                logger.error(f"处理失败: {result.errors}")
                return 1

            # 输出结果
            logger.info(f"\n处理完成:")
            logger.info(f"  视频: {result.video_path}")
            logger.info(f"  音频: {result.audio_path}")
            logger.info(f"  转写: {result.transcript_path}")
            if result.feishu_doc:
                logger.info(f"  飞书: {result.feishu_doc.url}")

            return 0

    except ConfigurationError as e:
        logger.error(f"配置错误: {e}")
        return 1
    except KeyboardInterrupt:
        logger.warning("处理被用户中断")
        return 130
    except Exception as e:
        logger.error(f"未预期的错误: {e}")
        if args.verbose:
            import traceback
            traceback.print_exc()
        return 1


def run_with_watchdog_and_tracking(
    processor: 'BiliFeiProcessor',
    url: str,
    video_id: Optional[str] = None,
    enable_watchdog: bool = False,
    heartbeat_file: Optional[Path] = None,
    heartbeat_interval: float = 30.0
) -> ProcessResult:
    """
    在看门狗监控和进度跟踪下运行视频处理

    Args:
        processor: 处理器实例
        url: 视频 URL
        video_id: 视频 ID
        enable_watchdog: 是否启用看门狗
        heartbeat_file: 心跳文件
        heartbeat_interval: 心跳间隔（秒）

    Returns:
        处理结果
    """
    task_id = video_id or processor._extract_video_id(url)

    # 注册进度跟踪
    processor.progress_tracker.record_task(
        task_id=task_id,
        url=url,
        status="processing",
        progress=10
    )

    # 启动心跳服务
    heartbeat_shutdown = None
    if not enable_watchdog:
        heartbeat_shutdown = start_heartbeat_service(
            heartbeat_file or Path(".heartbeat"),
            interval=heartbeat_interval
        )

    try:
        # 执行处理
        result = processor.process_video(url, video_id)

        # 更新进度
        if not result.errors:
            processor.progress_tracker.record_task(
                task_id=task_id,
                url=url,
                status="completed",
                progress=100,
                output_files={
                    "transcript": str(result.transcript_path) if result.transcript_path else None,
                    "audio": str(result.audio_path) if result.audio_path else None,
                    "video": str(result.video_path) if result.video_path else None
                }
            )
        else:
            processor.progress_tracker.record_task(
                task_id=task_id,
                url=url,
                status="failed",
                progress=0,
                failed_reason="; ".join(result.errors)
            )

        return result

    except Exception as e:
        processor.progress_tracker.record_task(
            task_id=task_id,
            url=url,
            status="failed",
            progress=0,
            failed_reason=str(e)
        )
        raise

    finally:
        # 停止心跳服务
        if heartbeat_shutdown:
            heartbeat_shutdown.set()


if __name__ == "__main__":
    sys.exit(main())
