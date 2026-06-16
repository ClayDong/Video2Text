# Bili-fei 视频下载模块

"""
视频下载模块
- 使用 yt-dlp 下载 B 站视频
- 支持各种格式和质量
- 断点续传
"""

import os
import re
import subprocess
import shutil
import time
from pathlib import Path
import threading
from typing import Optional, List, Tuple
import json

from bili2fei.config import Config, get_global_config
from bili2fei.utils import (
    sanitize_filename,
    format_size,
    retry,
    RateLimiter,
    ensure_directory
)
from bili2fei.log_manager import get_global_logger

logger = get_global_logger()
config = get_global_config()


class DownloadError(Exception):
    """下载异常"""
    pass



def _safe_wait(process, timeout=300):
    """????????????????"""
    try:
        process.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        logger.error(f"process timeout ({timeout}s), killing PID={process.pid}")
        process.kill()
        process.wait(timeout=10)
        raise DownloadError(f"execution timeout ({timeout}s)")

class VideoDownloader:
    """视频下载器 - 使用 yt-dlp"""

    def __init__(self, config: Optional[Config] = None):
        self.config = config or get_global_config()
        self._checkYTDLPLocation()
        self.rate_limiter = RateLimiter(max_calls=1, period=0.5)  # 限制调用频率

    def _checkYTDLPLocation(self) -> None:
        """检查 yt-dlp 是否可用"""
        yt_dlp_path = shutil.which('yt-dlp')
        if yt_dlp_path is None:
            import sys
            scripts_dir = Path(sys.executable).parent / 'Scripts'
            yt_dlp_candidate = scripts_dir / 'yt-dlp.exe' if sys.platform == 'win32' else scripts_dir / 'yt-dlp'
            if yt_dlp_candidate.exists():
                yt_dlp_path = str(yt_dlp_candidate)
        if yt_dlp_path is None:
            raise DownloadError("yt-dlp 未找到，请确保已安装：pip install yt-dlp (所有平台), macOS: brew install yt-dlp")
        self.yt_dlp_path = yt_dlp_path

    def get_video_info(self, url: str) -> dict:
        """
        获取视频信息（不下载）

        Args:
            url: 视频 URL

        Returns:
            视频信息字典
        """
        self.rate_limiter.acquire()

        try:
            cmd = [
                self.yt_dlp_path,
                '--dump-json',
                '--no-warnings',
                '--add-header', 'User-Agent:Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36',
                '--add-header', 'Accept:text/html,application/xhtml+xml,application/xml;q=0.9,image/webp,*/*;q=0.8',
                '--add-header', 'Accept-Language:zh-CN,zh;q=0.8,en;q=0.6',
                '--referer', 'https://www.bilibili.com/',
                '--extractor-args', 'bilibili:min_comments=0',
                '--no-check-certificates',
                '--geo-bypass',
                url
            ]

            # Add cookies if available
            import os
            cookie_files = ['cookies.txt', 'config/cookies.txt', '../cookies.txt']
            for cookie_file in cookie_files:
                if os.path.exists(cookie_file):
                    cmd.extend(['--cookies', cookie_file])
                    break

            result = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=60
            )

            if result.returncode != 0:
                raise DownloadError(f"获取视频信息失败: {result.stderr}")

            return json.loads(result.stdout)

        except subprocess.TimeoutExpired:
            raise DownloadError("获取视频信息超时")
        except json.JSONDecodeError as e:
            raise DownloadError(f"解析视频信息失败: {e}")

    def extract_playlist_videos(self, playlist_url: str) -> List[dict]:
        """
        从播放列表提取视频信息

        Args:
            playlist_url: 播放列表 URL

        Returns:
            视频信息列表
        """
        self.rate_limiter.acquire()

        try:
            cmd = [
                self.yt_dlp_path,
                '--flat-playlist',
                '--dump-json',
                playlist_url
            ]

            result = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=120
            )

            if result.returncode != 0:
                raise DownloadError(f"提取播放列表失败: {result.stderr}")

            videos = []
            for line in result.stdout.strip().split('\n'):
                if line:
                    try:
                        videos.append(json.loads(line))
                    except json.JSONDecodeError:
                        continue

            return videos

        except subprocess.TimeoutExpired:
            raise DownloadError("提取播放列表超时")

    def download_video(
        self,
        url: str,
        output_dir: Path,
        quality: Optional[str] = None,
        filename_template: Optional[str] = None,
        progress_callback = None
    ) -> Path:
        """
        下载视频

        Args:
            url: 视频 URL
            output_dir: 输出目录
            quality: 视频质量（1080p, 720p, 480p, best）
            filename_template: 自定义文件名模板
            progress_callback: 进度回调函数

        Returns:
            下载的文件路径
        """
        ensure_directory(output_dir)
        quality = quality or self.config.download.quality

        # 构建 yt-dlp 命令
        cmd = [
            self.yt_dlp_path,
            '-f', self._get_format_string(quality),
            '-o', str(output_dir / self._get_output_template(filename_template)),
            '--merge-output-format', 'mp4',
        ]

        # 重试配置
        cmd.extend([
            '--retries', str(self.config.download.retry_times),
            '--fragment-retries', str(self.config.download.retry_times),
        ])

        # 超时和连接
        cmd.extend([
            '--socket-timeout', str(self.config.download.timeout),
            '--concurrent-fragments', str(self.config.download.max_connections),
        ])

        # 代理
        if self.config.download.proxy:
            cmd.extend(['--proxy', self.config.download.proxy])

        # Bilibili specific settings to avoid 412 errors
        cmd.extend([
            '--add-header', 'User-Agent:Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36',
            '--add-header', 'Accept:text/html,application/xhtml+xml,application/xml;q=0.9,image/webp,*/*;q=0.8',
            '--add-header', 'Accept-Language:zh-CN,zh;q=0.8,en;q=0.6',
            '--add-header', 'Accept-Encoding:gzip, deflate, br',
            '--add-header', 'Connection:keep-alive',
            '--add-header', 'Upgrade-Insecure-Requests:1',
            '--add-header', 'Sec-Fetch-Dest:document',
            '--add-header', 'Sec-Fetch-Mode:navigate',
            '--add-header', 'Sec-Fetch-Site:none',
            '--add-header', 'Sec-Fetch-User:?1',
            '--add-header', 'Pragma:no-cache',
            '--add-header', 'Cache-Control:no-cache'
        ])

        # Try to use cookies if available
        import os
        cookie_files = ['cookies.txt', 'config/cookies.txt', '../cookies.txt']
        for cookie_file in cookie_files:
            if os.path.exists(cookie_file):
                cmd.extend(['--cookies', cookie_file])
                break

        # Additional Bilibili-specific options
        cmd.extend([
            '--referer', 'https://www.bilibili.com/',
            '--extractor-args', 'bilibili:min_comments=0',
            '--no-check-certificates',
            '--ignore-errors',
            '--geo-bypass',
            '--extractor-retries', '3'
        ])

        # 开启重试
        cmd.extend([
            '--buffer-size', '16M',
            '--no-part',
            '--no-mtime'
        ])

        # 如果需要弹幕
        if self.config.download.with_danmaku:
            cmd.append('--write-sub')
            cmd.append('--sub-langs')
            cmd.append('zh-Hans')

        cmd.append(url)

        logger.info(f"开始下载视频: {url}")
        logger.info(f"输出目录: {output_dir}")
        logger.info(f"视频质量: {quality}")

        # 执行下载
        try:
            self.rate_limiter.acquire()

            process = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                bufsize=1
            )

            # 实时输出进度
            for line in process.stdout:
                line = line.strip()
                if line:
                    if '[download]' in line or '[ffmpeg]' in line:
                        logger.debug(line)
                        # 尝试解析进度
                        progress = self._parse_progress(line)
                        if progress and progress_callback:
                            progress_callback(progress)

            _safe_wait(process, timeout=600)

            if process.returncode != 0:
                raise DownloadError(f"下载失败，退出码: {process.returncode}")

        except subprocess.TimeoutExpired:
            raise DownloadError("下载超时")

        # 查找下载的文件
        video_file = self._find_downloaded_file(output_dir, url)

        if video_file:
            logger.info(f"下载完成: {video_file}")
            logger.info(f"文件大小: {format_size(video_file.stat().st_size)}")
            return video_file
        else:
            raise DownloadError("无法找到下载的视频文件")

    def download_audio_only(
        self,
        url: str,
        output_dir: Path,
        progress_callback = None,
        filename_template: Optional[str] = None
    ) -> Path:
        """
        仅下载音频

        Args:
            url: 视频 URL
            output_dir: 输出目录
            progress_callback: 进度回调

        Returns:
            音频文件路径
        """
        ensure_directory(output_dir)

        output_template = str(output_dir / (filename_template or '%(title)s.%(ext)s'))
        
        cmd = [
            self.yt_dlp_path,
            '-f', 'bestaudio[ext=m4a]/bestaudio',
            '-x',  # 提取音频
            '--audio-format', 'mp3',
            '--audio-quality', '0',  # 最高质量
            '-o', output_template,
            '--retries', str(self.config.download.retry_times),
            '--socket-timeout', str(self.config.download.timeout),
            url
        ]

        if self.config.download.proxy:
            cmd.extend(['--proxy', self.config.download.proxy])

        # Bilibili specific settings to avoid 412 errors
        cmd.extend([
            '--add-header', 'User-Agent:Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36',
            '--add-header', 'Accept:text/html,application/xhtml+xml,application/xml;q=0.9,image/webp,*/*;q=0.8',
            '--add-header', 'Accept-Language:zh-CN,zh;q=0.8,en;q=0.6',
            '--add-header', 'Accept-Encoding:gzip, deflate, br',
            '--add-header', 'Connection:keep-alive',
            '--add-header', 'Upgrade-Insecure-Requests:1',
            '--add-header', 'Sec-Fetch-Dest:document',
            '--add-header', 'Sec-Fetch-Mode:navigate',
            '--add-header', 'Sec-Fetch-Site:none',
            '--add-header', 'Sec-Fetch-User:?1',
            '--add-header', 'Pragma:no-cache',
            '--add-header', 'Cache-Control:no-cache'
        ])

        # Try to use cookies if available
        import os
        cookie_files = ['cookies.txt', 'config/cookies.txt', '../cookies.txt']
        for cookie_file in cookie_files:
            if os.path.exists(cookie_file):
                cmd.extend(['--cookies', cookie_file])
                break

        # Additional Bilibili-specific options
        cmd.extend([
            '--referer', 'https://www.bilibili.com/',
            '--extractor-args', 'bilibili:min_comments=0',
            '--no-check-certificates',
            '--ignore-errors',
            '--geo-bypass',
            '--extractor-retries', '3'
        ])

        try:
            self.rate_limiter.acquire()

            download_start_time = time.time()

            process = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                bufsize=1
            )

            output_lines = []
            downloaded_filename = None
            for line in process.stdout:
                line = line.strip()
                output_lines.append(line)
                if line and '[download]' in line:
                    logger.debug(line)
                    dest_match = re.search(r'Destination:\s*(.+)', line)
                    if dest_match:
                        downloaded_filename = dest_match.group(1)
                    progress = self._parse_progress(line)
                    if progress and progress_callback:
                        progress_callback(progress)
                elif line:
                    logger.debug(f"yt-dlp: {line}")

            _safe_wait(process, timeout=600)

            if downloaded_filename and Path(downloaded_filename).exists():
                audio_file = Path(downloaded_filename)
            else:
                audio_file = self._find_downloaded_file(output_dir, url, only_audio=True, min_mtime=download_start_time)

            if audio_file and audio_file.exists():
                logger.info(f"音频下载完成: {audio_file}")
                if process.returncode != 0:
                    logger.warning(f"yt-dlp 退出码非零，但文件已下载: {process.returncode}")
                return audio_file

            if process.returncode != 0:
                full_output = '\n'.join(output_lines[-20:]) if len(output_lines) > 20 else '\n'.join(output_lines)
                raise DownloadError(f"音频下载失败: {process.returncode}\n最后输出:\n{full_output}")

        except subprocess.TimeoutExpired:
            raise DownloadError("音频下载超时")

        raise DownloadError("无法找到下载的音频文件")

    def download_with_resume(
        self,
        url: str,
        output_dir: Path,
        resume_file: Optional[Path] = None,
        quality: Optional[str] = None
    ) -> Tuple[Path, bool]:
        """
        支持断点续传的下载

        Args:
            url: 视频 URL
            output_dir: 输出目录
            resume_file: 残留的.part文件
            quality: 视频质量

        Returns:
            (文件路径, 是否从断点恢复)
        """
        ensure_directory(output_dir)
        quality = quality or self.config.download.quality

        # 检查是否有未完成的下载
        resumed = False
        if resume_file and resume_file.exists():
            logger.info(f"发现未完成的下载: {resume_file}")
            resumed = True

        video_file = self.download_video(url, output_dir, quality)

        # 清理残留文件
        for part_file in output_dir.glob("*.part"):
            part_file.unlink(missing_ok=True)

        return video_file, resumed

    @retry(max_attempts=3, delay=1.0, backoff=2.0, exceptions=(DownloadError,))
    def download_with_retry(self, *args, **kwargs) -> Path:
        """带重试的下载"""
        return self.download_video(*args, **kwargs)

    def _get_format_string(self, quality: str) -> str:
        """获取 yt-dlp 格式字符串"""
        quality_map = {
            '1080p': 'bestvideo[height<=1080]+bestaudio/best[height<=1080]',
            '720p': 'bestvideo[height<=720]+bestaudio/best[height<=720]',
            '480p': 'bestvideo[height<=480]+bestaudio/best[height<=480]',
            'best': 'bestvideo+bestaudio/best'
        }
        return quality_map.get(quality, 'bestvideo+bestaudio/best')

    def _get_output_template(self, custom_template: Optional[str] = None) -> str:
        """获取输出文件名模板"""
        if custom_template:
            return custom_template
        return '%(title)s_%(id)s.%(ext)s'

    def _find_downloaded_file(
        self,
        directory: Path,
        url: str,
        only_audio: bool = False,
        min_mtime: Optional[float] = None
    ) -> Optional[Path]:
        """查找下载的文件"""
        # 从 yt-dlp 获取视频 ID
        try:
            video_info = self.get_video_info(url)
            video_id = video_info.get('id', '')
        except Exception:
            video_id = ''

        # 尝试多种查找策略
        extensions = ['.mp4', '.m4a', '.webm'] if not only_audio else ['.mp3', '.m4a']

        for ext in extensions:
            # 策略 1: 通过 ID 查找
            if video_id:
                file = directory.glob(f"*{video_id}*{ext}")
                for f in file:
                    if min_mtime is None or f.stat().st_mtime >= min_mtime:
                        return f

            # 策略 2: 查找最新文件
            files = list(directory.glob(f"*{ext}"))
            if files:
                if min_mtime is not None:
                    files = [f for f in files if f.stat().st_mtime >= min_mtime]
                if files:
                    return max(files, key=lambda f: f.stat().st_mtime)

        return None

    def _parse_progress(self, line: str) -> Optional[float]:
        """解析下载进度"""
        # 尝试匹配百分比
        percent_match = re.search(r'(\d+\.?\d*)%', line)
        if percent_match:
            return float(percent_match.group(1))

        # 尝试匹配字节数
        downloaded_match = re.search(r'Downloading\s+(\d+\.?\d*\s*[KMG]?B)', line, re.IGNORECASE)
        if downloaded_match:
            # 这里简化处理，实际需要总大小
            return None

        return None

    def get_available_formats(self, url: str) -> List[dict]:
        """
        获取可用的格式列表

        Args:
            url: 视频 URL

        Returns:
            格式列表
        """
        self.rate_limiter.acquire()

        try:
            cmd = [
                self.yt_dlp_path,
                '--list-formats',
                url
            ]

            result = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=60
            )

            if result.returncode != 0:
                raise DownloadError(f"获取格式列表失败: {result.stderr}")

            # 解析格式列表
            formats = []
            lines = result.stdout.strip().split('\n')

            for line in lines:
                # 跳过表头和空行
                if not line.strip() or line.startswith('#'):
                    continue

                # 简单解析：提取格式信息
                format_info = self._parse_format_line(line)
                if format_info:
                    formats.append(format_info)

            return formats

        except subprocess.TimeoutExpired:
            raise DownloadError("获取格式列表超时")

    def _parse_format_line(self, line: str) -> Optional[dict]:
        """解析格式行"""
        # yt-dlp --list-formats 输出格式:
        # [format id] extension] [resolution] [filesize]

        parts = line.split()
        if len(parts) < 4:
            return None

        try:
            return {
                'id': parts[0].strip('[]'),
                'extension': parts[1].strip('[]'),
                'resolution': parts[2].strip('[]'),
                'filesize': parts[3].strip('[]') if len(parts) > 3 else 'N/A'
            }
        except (IndexError, ValueError):
            return None


# 兼容性函数
def download_video(url: str, output_dir: Path, **kwargs) -> Path:
    """便捷的下载函数"""
    downloader = VideoDownloader()
    return downloader.download_video(url, output_dir, **kwargs)


def download_audio(url: str, output_dir: Path) -> Path:
    """便捷的音频下载函数"""
    downloader = VideoDownloader()
    return downloader.download_audio_only(url, output_dir)


if __name__ == "__main__":
    import sys

    if len(sys.argv) < 2:
        print("用法: python downloader.py <url> [output_dir]")
        sys.exit(1)

    url = sys.argv[1]
    output_dir = Path(sys.argv[2]) if len(sys.argv) > 2 else Path("output/videos")

    try:
        logger.info(f"开始下载: {url}")
        video_path = download_video(url, output_dir)
        logger.info(f"下载成功: {video_path}")
    except DownloadError as e:
        logger.error(f"下载失败: {e}")
        sys.exit(1)
