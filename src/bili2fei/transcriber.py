# Bili-fei 语音转录模块

"""
语音转录模块
- 支持 Groq API 转录（默认推荐，不需要 torch）
- 支持 OpenAI API 转录
- 支持本地 Whisper（faster-whisper/openai-whisper，需要 torch，仅当 torch 可正常加载时启用）
- 自动检测 torch 可用性，不可用时自动降级到 API 模式
- 长音频分段处理
"""

import os as _os
# 在模块级别（所有导入之前）设置环境变量，避免 Windows 下 torch/whisper 卡住
_os.environ["CUDA_VISIBLE_DEVICES"] = ""
_os.environ["OMP_NUM_THREADS"] = "1"
_os.environ["OPENBLAS_NUM_THREADS"] = "1"
_os.environ["MKL_NUM_THREADS"] = "1"
_os.environ["VECLIB_MAXIMUM_THREADS"] = "1"
_os.environ["NUMEXPR_NUM_THREADS"] = "1"
_os.environ["KMP_DUPLICATE_LIB_OK"] = "TRUE"

import sys
import time
import subprocess
import json
import importlib.util
from pathlib import Path
from typing import Optional, List, Tuple, Dict, Any
from dataclasses import dataclass

from bili2fei.config import Config, get_global_config
from bili2fei.utils import (
    sanitize_filename,
    format_size,
    split_file,
    retry,
    RateLimiter,
    ensure_directory
)
from bili2fei.audio import AudioProcessor, AudioExtractionError
from bili2fei.log_manager import get_global_logger

logger = get_global_logger()


# ---------------------------------------------------------------------------
# 关键修复：faster-whisper 内部会 import torch，但运行时不需要。
# 如果 torch.dll 损坏（DLL 初始化失败），提供一个空 stub 让 import 不报错。
# ---------------------------------------------------------------------------
import sys
import importlib

# ---------------------------------------------------------------------------
# ??????
# ---------------------------------------------------------------------------
import concurrent.futures

def _run_with_timeout(func, timeout=600, *args, **kwargs):
    """???????????????? TimeoutError"""
    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as executor:
        future = executor.submit(func, *args, **kwargs)
        try:
            return future.result(timeout=timeout)
        except concurrent.futures.TimeoutError:
            raise TranscriptionError(f"transcribe timeout ({timeout}s)")


try:
    import torch  # noqa: F401  真实可用
    _TORCH_REAL = True
except Exception:
    # torch 不可用，给 faster-whisper 一个空 stub（带 __spec__）
    class _TorchStub:
        __spec__ = None
        __version__ = "0.0.0-stub"
        def __getattr__(self, name): return None
        def __bool__(self): return False
    _stub = _TorchStub()
    sys.modules["torch"] = _stub
    _TORCH_REAL = False


# ---------------------------------------------------------------------------
# torch 可用性检测（轻量：先用 find_spec 检查，实际使用时才 import）
# ---------------------------------------------------------------------------
_TORCH_AVAILABLE: Optional[bool] = None


def is_torch_available() -> bool:
    """
    判断 torch 是否能被安全导入。
    使用 importlib.util.find_spec 做第一层轻量检测，避免启动子进程。
    """
    global _TORCH_AVAILABLE
    if _TORCH_AVAILABLE is not None:
        return _TORCH_AVAILABLE

    # 第一层：find_spec 检测包是否存在（不实际导入，很快）
    spec = importlib.util.find_spec('torch')
    if spec is None:
        _TORCH_AVAILABLE = False
        logger.info("torch 未安装，本地 Whisper 不可用")
        return False

    # 第二层：真正尝试导入，带超时保护
    try:
        import torch
        _TORCH_AVAILABLE = True
        logger.info(f"torch 可用（版本 {torch.__version__}）")
    except Exception as e:
        _TORCH_AVAILABLE = False
        logger.warning(f"torch 导入失败: {e}")

    return _TORCH_AVAILABLE


# ---------------------------------------------------------------------------
# 数据类型
# ---------------------------------------------------------------------------
@dataclass
class TranscriptionResult:
    """转录结果"""
    text: str
    language: str
    duration: float
    words: Optional[List[dict]] = None
    segments: Optional[List[dict]] = None


class TranscriptionError(Exception):
    """转录异常"""
    pass


# ---------------------------------------------------------------------------
# 转录器基类
# ---------------------------------------------------------------------------
class BaseTranscriber:
    """转录器基类"""

    def transcribe(
        self,
        audio_file: Path,
        language: Optional[str] = None,
        progress_callback=None
    ) -> TranscriptionResult:
        """带超时保护的转录方法"""
        timeout = getattr(self, 'TRANSCRIBE_TIMEOUT', 600)
        return _run_with_timeout(self._do_transcribe, timeout, audio_file, language, progress_callback)

    def _do_transcribe(
        self,
        audio_file: Path,
        language: Optional[str] = None,
        progress_callback=None
    ) -> TranscriptionResult:
        raise NotImplementedError


# ---------------------------------------------------------------------------
# 本地 Whisper 转录器（基于 faster-whisper / openai-whisper，需要 torch）
# ---------------------------------------------------------------------------
class WhisperTranscriber(BaseTranscriber):
    """Whisper 转录器 - 本地模式（需要 torch 可正常加载）"""
    TRANSCRIBE_TIMEOUT = 1800  # 30分钟
    MAX_SEGMENT_TIMEOUT = 300  # 5分钟æ¯æ®µ

    def __init__(self, config: Optional[Config] = None):
        self.config = config or get_global_config()
        self.model_name = self.config.transcribe.model
        self.model = None
        self._whisper_backend = None  # "faster_whisper" or "openai_whisper"
        logger.info(f"初始化 WhisperTranscriber，模型: {self.model_name}")
        self._load_model()

    def _load_model(self) -> None:
        """加载 Whisper 模型（先尝试 faster-whisper，失败则回退到 openai-whisper）"""
        # 跳过 torch 检查——faster-whisper 实际不需要 torch
        # torch 已在模块顶部 stub 过，DLL 损坏也能跑

        try:
            from faster_whisper import WhisperModel
            model_path = self.config.transcribe.whisper_model_path
            if model_path and Path(model_path).exists():
                logger.info(f"使用本地模型路径: {model_path}")
                self.model = WhisperModel(
                    model_path, device="cpu", compute_type="int8", local_files_only=True
                )
            else:
                logger.info(f"加载 faster-whisper 模型: {self.model_name}")
                self.model = WhisperModel(
                    self.model_name, device="cpu", compute_type="int8"
                )
            self._whisper_backend = "faster_whisper"
            logger.info("模型加载完成（faster-whisper）")
            return
        except Exception as e:
            logger.warning(f"faster-whisper 加载失败: {e}")
            logger.info("回退到 openai-whisper...")

        try:
            import whisper as _openai_whisper
            model_path = self.config.transcribe.whisper_model_path
            if model_path and Path(model_path).exists():
                logger.info(f"加载本地 openai-whisper 模型: {model_path}")
                self.model = _openai_whisper.load_model(model_path)
            else:
                logger.info(f"加载 openai-whisper 模型: {self.model_name}")
                self.model = _openai_whisper.load_model(self.model_name)
            self._whisper_backend = "openai_whisper"
            logger.info("模型加载完成（openai-whisper）")
        except Exception as e:
            raise TranscriptionError(f"所有本地转录后端均加载失败: {e}")

    def _do_transcribe(
        self,
        audio_file: Path,
        language: Optional[str] = None,
        progress_callback=None
    ) -> TranscriptionResult:
        language = language or self.config.transcribe.language
        logger.info(f"开始转录: {audio_file}")
        logger.info(f"语言: {language}, 模型: {self.model_name}")

        if not audio_file.exists():
            raise TranscriptionError(f"音频文件不存在: {audio_file}")

        if self._whisper_backend == "faster_whisper":
            return self._transcribe_faster(audio_file, language)
        else:
            return self._transcribe_openai(audio_file, language)

    def _transcribe_faster(self, audio_file: Path, language: str) -> TranscriptionResult:
        """
        使用 faster-whisper 转录。

        faster-whisper 返回的是 (segments_generator, info) 元组，
        segments 是一个生成器，逐段 yield 识别结果。
        """
        try:
            segments, info = self.model.transcribe(
                str(audio_file),
                language=language if language != "auto" else None,
                task="transcribe",
                beam_size=5,
                vad_filter=False,
            )

            text_parts: List[str] = []
            segments_list: List[dict] = []
            for seg in segments:
                text_parts.append(seg.text)
                segments_list.append({
                    'start': seg.start,
                    'end': seg.end,
                    'text': seg.text,
                })

            combined_text = "".join(text_parts)
            end_time = segments_list[-1]['end'] if segments_list else 0

            transcription = TranscriptionResult(
                text=combined_text,
                language=getattr(info, 'language', language),
                duration=end_time,
                segments=segments_list,
            )
            logger.info(f"转录完成: {len(combined_text)} 字符")
            return transcription

        except Exception as e:
            raise TranscriptionError(f"faster-whisper 转录失败: {e}")

    def _transcribe_openai(self, audio_file: Path, language: str) -> TranscriptionResult:
        """使用 openai-whisper 转录"""
        try:
            import whisper as _openai_whisper
            result = self.model.transcribe(
                str(audio_file), language=language,
                task="transcribe", fp16=False, verbose=False,
            )
            text = result.get('text', '')
            segments_list = []
            for seg in result.get('segments', []):
                segments_list.append({
                    'start': seg.get('start', 0),
                    'end': seg.get('end', 0),
                    'text': seg.get('text', ''),
                })
            duration = (
                result.get('segments', [{}])[-1].get('end', 0)
                if result.get('segments') else 0
            )
            return TranscriptionResult(
                text=text, language=result.get('language', language),
                duration=duration, segments=segments_list,
            )
        except Exception as e:
            raise TranscriptionError(f"openai-whisper 转录失败: {e}")


# ---------------------------------------------------------------------------
# Groq API 转录器
# ---------------------------------------------------------------------------
class GroqTranscriber(BaseTranscriber):
    """Groq API 转录器"""
    TRANSCRIBE_TIMEOUT = 600  # 10分钟

    def __init__(self, config: Optional[Config] = None):
        self.config = config or get_global_config()
        self.client = None
        self.model = "whisper-large-v3-turbo"
        self._load_client()

    def _load_client(self) -> None:
        api_key = _os.environ.get("GROQ_API_KEY") or self.config.groq_api_key
        if not api_key:
            raise TranscriptionError(
                "未设置 GROQ_API_KEY 环境变量，无法使用 Groq 转录。\n"
                "请在 .env 文件中设置 GROQ_API_KEY=your_key_here"
            )
        try:
            from groq import Groq
            self.client = Groq(api_key=api_key)
            logger.info("Groq 客户端初始化成功")
        except ImportError:
            raise TranscriptionError("请安装 groq: pip install groq")

    def _do_transcribe(
        self, audio_file: Path, language: Optional[str] = None, progress_callback=None
    ) -> TranscriptionResult:
        language = language or self.config.transcribe.language
        logger.info(f"开始 Groq 转录: {audio_file}")
        if not audio_file.exists():
            raise TranscriptionError(f"音频文件不存在: {audio_file}")

        max_size = 25 * 1024 * 1024
        file_size = audio_file.stat().st_size
        if file_size > max_size:
            logger.info(f"音频文件 {file_size/1024/1024:.1f}MB 超过 25MB，需要压缩")
            return self._transcribe_large_audio(audio_file, language)
        return self._transcribe_file(audio_file, language)

    def _transcribe_file(self, audio_file: Path, language: str) -> TranscriptionResult:
        try:
            lang_map = {"zh": "zh", "en": "en", "ja": "ja"}
            groq_lang = lang_map.get(language, language)
            with open(audio_file, "rb") as f:
                response = self.client.audio.transcriptions.create(
                    model=self.model, file=(audio_file.name, f.read()),
                    language=groq_lang, response_format="verbose_json",
                )
            return TranscriptionResult(
                text=response.text, language=language,
                duration=getattr(response, 'duration', 0), segments=[]
            )
        except Exception as e:
            raise TranscriptionError(f"Groq 转录失败: {e}")

    def _transcribe_large_audio(self, audio_file: Path, language: str) -> TranscriptionResult:
        logger.info("压缩音频以满足 Groq 25MB 限制...")
        try:
            from bili2fei.audio import AudioProcessor
            processor = AudioProcessor(self.config)
            compressed_path = audio_file.parent / f"{audio_file.stem}_compressed.mp3"
            if compressed_path.exists():
                compressed_path.unlink()
            processor.convert_audio(
                audio_file, compressed_path, output_format="mp3", bitrate="64k"
            )
            if compressed_path.stat().st_size > 25 * 1024 * 1024:
                compressed_path2 = audio_file.parent / f"{audio_file.stem}_compressed2.mp3"
                subprocess.run([
                    "ffmpeg", "-y", "-i", str(compressed_path),
                    "-acodec", "mp3", "-b:a", "32k", "-ac", "1", "-ar", "22050",
                    str(compressed_path2)
                ], capture_output=True, timeout=120)
                compressed_path.unlink()
                compressed_path = compressed_path2
            result = self._transcribe_file(compressed_path, language)
            try:
                compressed_path.unlink(missing_ok=True)
            except Exception:
                pass
            return result
        except TranscriptionError:
            raise
        except Exception as e:
            raise TranscriptionError(f"大文件转录失败: {e}")


# ---------------------------------------------------------------------------
# OpenAI API 转录器
# ---------------------------------------------------------------------------
class OpenAITranscriber(BaseTranscriber):
    """OpenAI API 转录器"""
    TRANSCRIBE_TIMEOUT = 600  # 10分钟

    def __init__(self, config: Optional[Config] = None):
        self.config = config or get_global_config()
        self.client = None
        self.model = "whisper-1"
        self._load_client()

    def _load_client(self) -> None:
        api_key = _os.environ.get("OPENAI_API_KEY") or self.config.openai_api_key
        if not api_key:
            raise TranscriptionError(
                "未设置 OPENAI_API_KEY 环境变量，无法使用 OpenAI 转录。\n"
                "请在 .env 文件中设置 OPENAI_API_KEY=your_key_here"
            )
        try:
            from openai import OpenAI
            self.client = OpenAI(api_key=api_key)
            logger.info("OpenAI 客户端初始化成功")
        except ImportError:
            raise TranscriptionError("请安装 openai: pip install openai")

    def _do_transcribe(
        self, audio_file: Path, language: Optional[str] = None, progress_callback=None
    ) -> TranscriptionResult:
        language = language or self.config.transcribe.language
        logger.info(f"开始 OpenAI 转录: {audio_file}")
        if not audio_file.exists():
            raise TranscriptionError(f"音频文件不存在: {audio_file}")

        max_size = 25 * 1024 * 1024
        file_size = audio_file.stat().st_size
        if file_size > max_size:
            logger.info(f"音频文件 {file_size/1024/1024:.1f}MB 超过 25MB，需要压缩")
            return self._transcribe_large_audio(audio_file, language)
        return self._transcribe_file(audio_file, language)

    def _transcribe_file(self, audio_file: Path, language: str) -> TranscriptionResult:
        try:
            with open(audio_file, "rb") as f:
                response = self.client.audio.transcriptions.create(
                    model=self.model, file=(audio_file.name, f.read()),
                    language=language if language != "zh" else None,
                )
            return TranscriptionResult(
                text=response.text, language=language, duration=0, segments=[]
            )
        except Exception as e:
            raise TranscriptionError(f"OpenAI 转录失败: {e}")

    def _transcribe_large_audio(self, audio_file: Path, language: str) -> TranscriptionResult:
        logger.info("压缩音频以满足 OpenAI 25MB 限制...")
        try:
            from bili2fei.audio import AudioProcessor
            processor = AudioProcessor(self.config)
            compressed_path = audio_file.parent / f"{audio_file.stem}_compressed.mp3"
            if compressed_path.exists():
                compressed_path.unlink()
            processor.convert_audio(
                audio_file, compressed_path, output_format="mp3", bitrate="64k"
            )
            if compressed_path.stat().st_size > 25 * 1024 * 1024:
                compressed_path2 = audio_file.parent / f"{audio_file.stem}_compressed2.mp3"
                subprocess.run([
                    "ffmpeg", "-y", "-i", str(compressed_path),
                    "-acodec", "mp3", "-b:a", "32k", "-ac", "1", "-ar", "22050",
                    str(compressed_path2)
                ], capture_output=True, timeout=120)
                compressed_path.unlink()
                compressed_path = compressed_path2
            result = self._transcribe_file(compressed_path, language)
            try:
                compressed_path.unlink(missing_ok=True)
            except Exception:
                pass
            return result
        except TranscriptionError:
            raise
        except Exception as e:
            raise TranscriptionError(f"大文件转录失败: {e}")


# ---------------------------------------------------------------------------
# 转录器工厂
# ---------------------------------------------------------------------------
class TranscriberFactory:
    """转录器工厂"""

    @staticmethod
    def create(config: Optional[Config] = None) -> BaseTranscriber:
        config = config or get_global_config()
        mode = config.transcribe.mode

        if mode == "local":
            # 优先检测 faster-whisper 是否可用（不依赖 torch）
            try:
                from faster_whisper import WhisperModel  # noqa: F401
                # 验证模型文件存在
                model_path = config.transcribe.whisper_model_path
                if model_path and Path(model_path).exists():
                    logger.info(f"使用本地 faster-whisper 模型: {model_path}")
                    return WhisperTranscriber(config)
                logger.warning(f"本地模型路径无效: {model_path}")
            except Exception as e:
                logger.warning(f"faster-whisper 不可用: {e}")

            # 回退：检测 torch
            if not is_torch_available():
                logger.warning(
                    "本地 Whisper 不可用。\n"
                    "自动降级到 Groq API 模式。\n"
                    "如需使用本地模式，请修复 torch 环境或检查模型路径。"
                )
                return GroqTranscriber(config)
            return WhisperTranscriber(config)
        elif mode == "groq":
            return GroqTranscriber(config)
        elif mode == "openai":
            return OpenAITranscriber(config)
        else:
            raise TranscriptionError(f"不支持的转录模式: {mode}")

    @staticmethod
    def create_transcriber(config: Optional[Config] = None) -> BaseTranscriber:
        """兼容旧接口的别名"""
        return TranscriberFactory.create(config)


# ---------------------------------------------------------------------------
# 辅助函数
# ---------------------------------------------------------------------------
def save_transcription(
    result: TranscriptionResult, output_path: str,
    format: str = "txt", with_timestamps: bool = False
) -> None:
    output_path = Path(output_path)
    if format == "txt":
        with open(output_path, 'w', encoding='utf-8') as f:
            if with_timestamps and hasattr(result, 'segments') and result.segments:
                for segment in result.segments:
                    start = segment.get('start', 0)
                    end = segment.get('end', 0)
                    text = segment.get('text', '')
                    f.write(f"[{start:.1f}s -> {end:.1f}s] {text}\n")
            else:
                f.write(result.text if hasattr(result, 'text') else str(result))
    elif format == "json":
        data = {
            'text': result.text if hasattr(result, 'text') else str(result),
            'language': getattr(result, 'language', 'unknown'),
            'duration': getattr(result, 'duration', 0),
            'segments': getattr(result, 'segments', []),
        }
        with open(output_path, 'w', encoding='utf-8') as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
    else:
        raise TranscriptionError(f"不支持的输出格式: {format}")


def audio_to_text(audio_path: str, language: Optional[str] = None, mode: str = "local") -> TranscriptionResult:
    config = get_global_config()
    transcriber = TranscriberFactory.create(config)
    return transcriber.transcribe(Path(audio_path), language=language)
