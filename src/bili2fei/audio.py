# Bili-fei 音频提取模块

"""
音频提取模块
- 使用 ffmpeg 提取音频
- 音频格式转换
- 音频处理（降噪、裁剪等）
"""

import os
import subprocess
import shutil
from pathlib import Path
from typing import Optional, List, Tuple
import json

from bili2fei.config import Config, get_global_config
from bili2fei.utils import (
    sanitize_filename,
    format_size,
    calculate_md5,
    retry,
    RateLimiter,
    ensure_directory
)
from bili2fei.log_manager import get_global_logger

logger = get_global_logger()
config = get_global_config()


class AudioExtractionError(Exception):
    """音频提取异常"""
    pass


class AudioProcessor:
    """音频处理器 - 使用 ffmpeg"""

    def __init__(self, config: Optional[Config] = None):
        self.config = config or get_global_config()
        self._ffmpeg_checked = False
        self.rate_limiter = RateLimiter(max_calls=1, period=0.5)

    def _check_ffmpeg(self) -> None:
        """检查 ffmpeg 是否可用"""
        if self._ffmpeg_checked:
            return
        if shutil.which('ffmpeg') is None:
            raise AudioExtractionError("ffmpeg 未找到，请确保已安装：Windows 下载 https://ffmpeg.org/download.html, macOS: brew install ffmpeg, Linux: apt install ffmpeg")
        self._ffmpeg_checked = True

    def extract_audio(
        self,
        video_file: Path,
        output_file: Path,
        format: Optional[str] = None,
        bitrate: Optional[str] = None,
        sample_rate: Optional[int] = None,
        progress_callback = None
    ) -> Path:
        """
        从视频提取音频

        Args:
            video_file: 视频文件路径
            output_file: 输出音频文件路径
            format: 音频格式 (mp3, wav)
            bitrate: 码率 (128k, 192k, 320k)
            sample_rate: 采样率 (44100, 48000)
            progress_callback: 进度回调

        Returns:
            提取的音频文件路径
        """
        self._check_ffmpeg()
        ensure_directory(output_file.parent)

        format = format or self.config.audio.format
        bitrate = bitrate or self.config.audio.bitrate
        sample_rate = sample_rate or self.config.audio.sample_rate

        # 构建 ffmpeg 命令
        cmd = [
            'ffmpeg',
            '-i', str(video_file),
            '-vn',  # 不包含视频
            '-acodec', self._get_codec(format),
            '-ab', bitrate,
            '-ar', str(sample_rate),
            '-ac', str(self.config.audio.channels),
            '-y',  # 覆盖输出
        ]

        # 优化选项
        if format == 'mp3':
            cmd.extend(['-q:a', '2'])  # MP3 高质量
        elif format == 'wav':
            cmd.extend(['-sample_fmt', 's16'])  # 16-bit WAV

        # 添加输出文件
        cmd.append(str(output_file))

        logger.info(f"提取音频: {video_file} -> {output_file}")
        logger.info(f"格式: {format}, 码率: {bitrate}, 采样率: {sample_rate}Hz")

        try:
            self.rate_limiter.acquire()

            # 执行 ffmpeg
            process = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                encoding='utf-8',
                errors='ignore'
            )

            # 解析 ffmpeg 输出以获取进度
            duration = None
            for line in process.stdout:
                line = line.strip()

                # 获取视频总时长
                if duration is None and 'Duration:' in line:
                    duration = self._parse_duration(line)

                # 显示处理进度
                if 'time=' in line:
                    logger.debug(line)
                    if progress_callback:
                        time_processed = self._parse_time(line)
                        if duration and time_processed:
                            progress = min(100, (time_processed / duration) * 100)
                            progress_callback(progress)

            process.wait()

            if process.returncode != 0:
                output_file.unlink(missing_ok=True)
                raise AudioExtractionError(f"音频提取失败，退出码: {process.returncode}")

        except Exception as e:
            output_file.unlink(missing_ok=True)
            raise AudioExtractionError(f"音频提取异常: {e}")

        if output_file.exists():
            logger.info(f"音频提取完成: {output_file}")
            logger.info(f"文件大小: {format_size(output_file.stat().st_size)}")
            return output_file
        else:
            raise AudioExtractionError("音频提取后未找到输出文件")

    def convert_audio(
        self,
        input_file: Path,
        output_file: Path,
        output_format: str = "mp3",
        bitrate: str = "128k",
        progress_callback = None
    ) -> Path:
        """
        转换音频格式

        Args:
            input_file: 输入文件
            output_file: 输出文件
            output_format: 输出格式
            bitrate: 码率
            progress_callback: 进度回调

        Returns:
            转换后的音频文件
        """
        self._check_ffmpeg()
        ensure_directory(output_file.parent)

        cmd = [
            'ffmpeg',
            '-i', str(input_file),
            '-vn',
            '-acodec', self._get_codec(output_format),
            '-ab', bitrate,
            '-y',
        ]

        # 格式特定选项
        if output_format == 'mp3':
            cmd.extend(['-q:a', '2'])
        elif output_format == 'wav':
            cmd.extend(['-sample_fmt', 's16'])

        cmd.append(str(output_file))

        try:
            self.rate_limiter.acquire()

            process = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                encoding='utf-8',
                errors='ignore'
            )

            duration = None
            for line in process.stdout:
                line = line.strip()
                if duration is None and 'Duration:' in line:
                    duration = self._parse_duration(line)
                if 'time=' in line and progress_callback:
                    time_processed = self._parse_time(line)
                    if duration and time_processed:
                        progress = min(100, (time_processed / duration) * 100)
                        progress_callback(progress)

            process.wait()

            if process.returncode != 0:
                output_file.unlink(missing_ok=True)
                raise AudioExtractionError(f"音频转换失败: {process.returncode}")

        except Exception as e:
            output_file.unlink(missing_ok=True)
            raise AudioExtractionError(f"音频转换异常: {e}")

        return output_file

    def trim_audio(
        self,
        input_file: Path,
        output_file: Path,
        start: float = 0,
        duration: Optional[float] = None,
        progress_callback = None
    ) -> Path:
        """
        裁剪音频

        Args:
            input_file: 输入文件
            output_file: 输出文件
            start: 开始时间（秒）
            duration: 裁剪时长（秒）
            progress_callback: 进度回调

        Returns:
            裁剪后的音频文件
        """
        self._check_ffmpeg()
        ensure_directory(output_file.parent)

        cmd = [
            'ffmpeg',
            '-i', str(input_file),
            '-ss', str(start),
        ]

        if duration:
            cmd.extend(['-t', str(duration)])

        cmd.extend([
            '-c', 'copy',  # 编解码器复制（快速修剪）
            '-y',
            str(output_file)
        ])

        try:
            process = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                encoding='utf-8',
                errors='ignore'
            )

            for line in process.stdout:
                line = line.strip()
                if progress_callback and 'time=' in line:
                    progress_callback(50)  # 简化进度

            process.wait()

            if process.returncode != 0:
                output_file.unlink(missing_ok=True)
                raise AudioExtractionError(f"音频裁剪失败: {process.returncode}")

        except Exception as e:
            output_file.unlink(missing_ok=True)
            raise AudioExtractionError(f"音频裁剪异常: {e}")

        return output_file

    def normalize_audio(
        self,
        input_file: Path,
        output_file: Path,
        progress_callback = None
    ) -> Path:
        """
        标准化音频音量

        Args:
            input_file: 输入文件
            output_file: 输出文件
            progress_callback: 进度回调

        Returns:
            标准化后的音频文件
        """
        self._check_ffmpeg()
        ensure_directory(output_file.parent)

        cmd = [
            'ffmpeg',
            '-i', str(input_file),
            '-af', 'loudnorm=I=-16:TP=-1.5:LRA=11:print_format=json',
            '-y',
            str(output_file)
        ]

        try:
            process = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                encoding='utf-8',
                errors='ignore'
            )

            for line in process.stdout:
                line = line.strip()
                if progress_callback and 'time=' in line:
                    progress_callback(50)

            process.wait()

            if process.returncode != 0:
                output_file.unlink(missing_ok=True)
                raise AudioExtractionError(f"音频标准化失败: {process.returncode}")

        except Exception as e:
            output_file.unlink(missing_ok=True)
            raise AudioExtractionError(f"音频标准化异常: {e}")

        return output_file

    def remove_silence(
        self,
        input_file: Path,
        output_file: Path,
        threshold: str = "-50dB",
        duration: float = 0.5,
        progress_callback = None
    ) -> Path:
        """
        移除静音片段

        Args:
            input_file: 输入文件
            output_file: 输出文件
            threshold: 静音阈值
            duration: 静音持续时间
            progress_callback: 进度回调

        Returns:
            处理后的音频文件
        """
        self._check_ffmpeg()
        ensure_directory(output_file.parent)

        cmd = [
            'ffmpeg',
            '-i', str(input_file),
            '-af', f"silenceremove=start_periods=1:start_duration=0.1:start_threshold={threshold},silenceremove=stop_periods=1:stop_duration=0.1:stop_threshold={threshold}",
            '-y',
            str(output_file)
        ]

        try:
            process = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                encoding='utf-8',
                errors='ignore'
            )

            for line in process.stdout:
                line = line.strip()
                if progress_callback and 'time=' in line:
                    progress_callback(50)

            process.wait()

            if process.returncode != 0:
                output_file.unlink(missing_ok=True)
                raise AudioExtractionError(f"静音移除失败: {process.returncode}")

        except Exception as e:
            output_file.unlink(missing_ok=True)
            raise AudioExtractionError(f"静音移除异常: {e}")

        return output_file

    def get_audio_info(self, file_path: Path) -> dict:
        """
        获取音频信息

        Args:
            file_path: 音频文件路径

        Returns:
            音频信息字典
        """
        cmd = [
            'ffprobe',
            '-v', 'quiet',
            '-print_format', 'json',
            '-show_format',
            '-show_streams',
            str(file_path)
        ]

        try:
            process = subprocess.run(
                cmd,
                capture_output=True,
                encoding='utf-8',
                errors='ignore',
                timeout=30
            )

            if process.returncode != 0:
                return {}

            result = json.loads(process.stdout)

            # 解析信息
            info = {
                'format': result.get('format', {}).get('format_name', 'unknown'),
                'duration': float(result.get('format', {}).get('duration', 0)),
                'bitrate': int(result.get('format', {}).get('bit_rate', 0)),
                'size': int(result.get('format', {}).get('size', 0)),
                'streams': []
            }

            for stream in result.get('streams', []):
                if stream.get('codec_type') == 'audio':
                    info['streams'].append({
                        'codec': stream.get('codec_name', 'unknown'),
                        'sample_rate': int(stream.get('sample_rate', 0)),
                        'channels': int(stream.get('channels', 0)),
                        'bit_rate': int(stream.get('bit_rate', 0)),
                    })

            return info

        except Exception:
            return {}

    def split_audio(
        self,
        input_file: Path,
        output_dir: Path,
        chunk_duration: int = 600,  # 默认 10 分钟
        progress_callback = None
    ) -> List[Path]:
        """
        分割音频为多个片段

        Args:
            input_file: 输入文件
            output_dir: 输出目录
            chunk_duration: 每段时长（秒）
            progress_callback: 进度回调

        Returns:
            分割后的文件路径列表
        """
        ensure_directory(output_dir)

        info = self.get_audio_info(input_file)
        duration = info.get('duration', 0)

        if duration <= chunk_duration:
            return [input_file]

        output_files = []
        segment_length = chunk_duration
        start_time = 0
        segment_num = 0

        while start_time < duration:
            output_file = output_dir / f"{input_file.stem}_part{segment_num:03d}{input_file.suffix}"

            cmd = [
                'ffmpeg',
                '-i', str(input_file),
                '-ss', str(start_time),
                '-t', str(segment_length),
                '-c', 'copy',
                '-y',
                str(output_file)
            ]

            try:
                process = subprocess.run(
                    cmd,
                    capture_output=True,
                    encoding='utf-8',
                    errors='ignore',
                    timeout=120
                )

                if process.returncode == 0 and output_file.exists():
                    output_files.append(output_file)
                    logger.debug(f"分割片段: {output_file}")
                else:
                    output_file.unlink(missing_ok=True)

            except Exception as e:
                logger.warning(f"分割失败 ({segment_num}): {e}")

            start_time += segment_length
            segment_num += 1

            if progress_callback:
                progress_callback(min(100, (start_time / duration) * 100))

        return output_files

    def get_duration(self, file_path: Path) -> float:
        """获取音频时长（秒）"""
        info = self.get_audio_info(file_path)
        return info.get('duration', 0)

    @retry(max_attempts=3, delay=1.0, backoff=2.0, exceptions=(AudioExtractionError,))
    def extract_with_retry(self, *args, **kwargs) -> Path:
        """带重试的音频提取"""
        return self.extract_audio(*args, **kwargs)

    def _get_codec(self, format: str) -> str:
        """获取音频编码器"""
        codecs = {
            'mp3': 'libmp3lame',
            'wav': 'pcm_s16le',
            'm4a': 'aac',
            'ogg': 'libvorbis',
        }
        return codecs.get(format, 'libmp3lame')

    def _parse_duration(self, line: str) -> Optional[float]:
        """解析 ffmpeg 的 Duration 行"""
        import re
        match = re.search(r'Duration:\s*(\d+):(\d+):(\d+\.?\d*)', line)
        if match:
            hours, minutes, seconds = match.groups()
            return int(hours) * 3600 + int(minutes) * 60 + float(seconds)
        return None

    def _parse_time(self, line: str) -> Optional[float]:
        """解析 ffmpeg 的 time= 行"""
        import re
        match = re.search(r'time=(\d+):(\d+):(\d+\.?\d*)', line)
        if match:
            hours, minutes, seconds = match.groups()
            return int(hours) * 3600 + int(minutes) * 60 + float(seconds)
        return None


def extract_audio(
    video_file: Path,
    output_file: Path,
    **kwargs
) -> Path:
    """便捷的音频提取函数"""
    processor = AudioProcessor()
    return processor.extract_audio(video_file, output_file, **kwargs)


def convert_audio_format(
    input_file: Path,
    output_file: Path,
    output_format: str = "mp3"
) -> Path:
    """便捷的音频格式转换函数"""
    processor = AudioProcessor()
    return processor.convert_audio(input_file, output_file, output_format)


if __name__ == "__main__":
    import sys

    if len(sys.argv) < 3:
        print("用法: python audio_processor.py <video_file> <output_audio> [format]")
        sys.exit(1)

    video_file = Path(sys.argv[1])
    output_file = Path(sys.argv[2])
    audio_format = sys.argv[3] if len(sys.argv) > 3 else "mp3"

    try:
        logger.info(f"开始提取音频: {video_file}")
        audio_path = extract_audio(video_file, output_file, format=audio_format)
        logger.info(f"提取成功: {audio_path}")
    except AudioExtractionError as e:
        logger.error(f"提取失败: {e}")
        sys.exit(1)
