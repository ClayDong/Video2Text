# Bili-fei 配置管理

"""
配置管理模块
- 从 .env 文件加载配置
- 提供配置验证
- 支持默认值
"""

import os
import logging
from dataclasses import dataclass, field
from typing import Optional, Literal
from pathlib import Path

import yaml

logger = logging.getLogger(__name__)

# 项目根目录
PROJECT_ROOT = Path(__file__).parent.parent.parent
ENV_FILE = PROJECT_ROOT / ".env"
DEFAULT_CONFIG_FILE = PROJECT_ROOT / "config" / "config.yaml"


@dataclass
class DownloadConfig:
    """视频下载配置"""
    quality: Literal["1080p", "720p", "480p", "best"] = "best"
    with_danmaku: bool = False
    with_subtitle: bool = False
    max_connections: int = 8
    retry_times: int = 3
    timeout: int = 60
    proxy: Optional[str] = None


@dataclass
class AudioConfig:
    """音频提取配置"""
    format: Literal["mp3", "wav"] = "mp3"
    bitrate: str = "128k"
    sample_rate: int = 44100
    channels: int = 2
    crop_silence: bool = True


@dataclass
class TranscribeConfig:
    """语音转写配置"""
    mode: Literal["local", "groq", "openai"] = "local"
    language: str = "zh"
    model: str = "small"
    detect_language: bool = False
    temperature: float = 0.0
    crop_duration: int = 600  # 长音频分割长度（秒）
    whisper_model_path: Optional[str] = None


@dataclass
class FeishuConfig:
    """飞书配置"""
    app_id: Optional[str] = None
    app_secret: Optional[str] = None
    folder_token: str = "root"
    timeout: int = 30
    retry_times: int = 3
    rate_limit: int = 10  # 每秒请求次数


@dataclass
class SystemConfig:
    """系统配置"""
    debug: bool = False
    log_level: str = "INFO"
    output_dir: str = "output"
    log_dir: str = "logs"
    temp_dir: str = "temp"
    clean_temp: bool = True
    max_retries: int = 3
    retry_delay: int = 5


@dataclass
class Config:
    """主配置类"""
    download: DownloadConfig = field(default_factory=DownloadConfig)
    audio: AudioConfig = field(default_factory=AudioConfig)
    transcribe: TranscribeConfig = field(default_factory=TranscribeConfig)
    feishu: FeishuConfig = field(default_factory=FeishuConfig)
    system: SystemConfig = field(default_factory=SystemConfig)

    # API Keys
    groq_api_key: Optional[str] = None
    openai_api_key: Optional[str] = None

    @classmethod
    def load_from_env(cls) -> 'Config':
        """从环境变量加载配置（先加载 .env 文件）"""
        # 加载 .env 文件到 os.environ
        try:
            from dotenv import load_dotenv
            env_file = ENV_FILE
            if env_file.exists():
                load_dotenv(env_file, override=False)
                logger.debug(f"已加载 .env 文件: {env_file}")
        except ImportError:
            logger.warning("python-dotenv 未安装，跳过 .env 文件加载")

        config = cls()

        # Groq API Key
        config.groq_api_key = os.environ.get("GROQ_API_KEY")

        # OpenAI API Key
        config.openai_api_key = os.environ.get("OPENAI_API_KEY")

        # 飞书配置
        feishu_app_id = os.environ.get("FEISHU_APP_ID")
        feishu_app_secret = os.environ.get("FEISHU_APP_SECRET")

        if feishu_app_id and feishu_app_secret:
            config.feishu = FeishuConfig(
                app_id=feishu_app_id,
                app_secret=feishu_app_secret,
                folder_token=os.environ.get("FEISHU_FOLDER_TOKEN", "root")
            )

        # 系统配置
        config.system = SystemConfig(
            debug=os.environ.get("DEBUG", "false").lower() == "true",
            log_level=os.environ.get("LOG_LEVEL", "INFO"),
            output_dir=os.environ.get("OUTPUT_DIR", "output"),
            log_dir=os.environ.get("LOG_DIR", "logs")
        )

        # 转写配置
        transcribe_mode = os.environ.get("TRANSCRIBE_MODE", "local")
        if transcribe_mode not in ["local", "groq", "openai"]:
            transcribe_mode = "local"

        # 模型路径：优先用 WHISPER_MODEL_PATH 环境变量，默认指向 ~/models/faster-whisper-small
        default_model_path = str(Path.home() / "models" / "faster-whisper-small")
        whisper_model_path = os.environ.get("WHISPER_MODEL_PATH", default_model_path)
        if not Path(whisper_model_path).exists():
            whisper_model_path = None  # 退回自动下载

        config.transcribe = TranscribeConfig(
            mode=transcribe_mode,
            language=os.environ.get("TRANSCRIBE_LANGUAGE", "zh"),
            model=os.environ.get("WHISPER_MODEL", "small"),
            whisper_model_path=whisper_model_path,
        )

        logger.info(f"配置加载完成：转写模式={transcribe_mode}, 模型路径={whisper_model_path or '自动下载'}")
        return config

    @classmethod
    def load_from_yaml(cls, config_file: Optional[str] = None) -> 'Config':
        """从 YAML 文件加载配置"""
        path = Path(config_file) if config_file else DEFAULT_CONFIG_FILE

        if not path.exists():
            logger.warning(f"配置文件不存在：{path}，使用默认配置")
            return cls.load_from_env()

        with open(path, 'r', encoding='utf-8') as f:
            data = yaml.safe_load(f) or {}

        config = cls.load_from_env()

        # 应用 YAML 配置
        if 'download' in data:
            d = data['download']
            config.download = DownloadConfig(
                quality=d.get('quality', 'best'),
                with_danmaku=d.get('with_danmaku', False),
                with_subtitle=d.get('with_subtitle', False),
                max_connections=d.get('max_connections', 8),
                retry_times=d.get('retry_times', 3),
                timeout=d.get('timeout', 60),
                proxy=d.get('proxy')
            )

        if 'transcribe' in data:
            t = data['transcribe']
            config.transcribe = TranscribeConfig(
                mode=t.get('mode', 'local'),
                language=t.get('language', 'zh'),
                model=t.get('model', 'small'),
                temperature=t.get('temperature', 0.0),
                crop_duration=t.get('crop_duration', 600),
                whisper_model_path=t.get('whisper_model_path'),
            )

        if 'feishu' in data:
            f = data['feishu']
            # 环境变量优先！只有 YAML 有值且环境变量为空时才覆盖
            config.feishu = FeishuConfig(
                app_id=f.get('app_id') if (not config.feishu.app_id and f.get('app_id')) else config.feishu.app_id,
                app_secret=f.get('app_secret') if (not config.feishu.app_secret and f.get('app_secret')) else config.feishu.app_secret,
                folder_token=f.get('folder_token', 'root'),
                timeout=f.get('timeout', 30),
                retry_times=f.get('retry_times', 3),
                rate_limit=f.get('rate_limit', 10)
            )

        if 'system' in data:
            s = data['system']
            config.system = SystemConfig(
                debug=s.get('debug', False),
                log_level=s.get('log_level', 'INFO'),
                output_dir=s.get('output_dir', 'output'),
                log_dir=s.get('log_dir', 'logs'),
                temp_dir=s.get('temp_dir', 'temp'),
                clean_temp=s.get('clean_temp', True),
                max_retries=s.get('max_retries', 3),
                retry_delay=s.get('retry_delay', 5)
            )

        return config

    def save_to_yaml(self, config_file: str) -> None:
        """保存配置到 YAML 文件"""
        path = Path(config_file)
        path.parent.mkdir(parents=True, exist_ok=True)

        data = {
            'download': {
                'quality': self.download.quality,
                'with_danmaku': self.download.with_danmaku,
                'with_subtitle': self.download.with_subtitle,
                'max_connections': self.download.max_connections,
                'retry_times': self.download.retry_times,
                'timeout': self.download.timeout,
                'proxy': self.download.proxy
            },
            'transcribe': {
                'mode': self.transcribe.mode,
                'language': self.transcribe.language,
                'model': self.transcribe.model,
                'temperature': self.transcribe.temperature,
                'crop_duration': self.transcribe.crop_duration
            },
            'feishu': {
                'app_id': self.feishu.app_id,
                'app_secret': self.feishu.app_secret,
                'folder_token': self.feishu.folder_token,
                'timeout': self.feishu.timeout,
                'retry_times': self.feishu.retry_times,
                'rate_limit': self.feishu.rate_limit
            },
            'system': {
                'debug': self.system.debug,
                'log_level': self.system.log_level,
                'output_dir': self.system.output_dir,
                'log_dir': self.system.log_dir,
                'temp_dir': self.system.temp_dir,
                'clean_temp': self.system.clean_temp,
                'max_retries': self.system.max_retries,
                'retry_delay': self.system.retry_delay
            }
        }

        with open(path, 'w', encoding='utf-8') as f:
            yaml.dump(data, f, allow_unicode=True, default_flow_style=False)

        logger.info(f"配置已保存到：{path}")


def get_config(config_file: Optional[str] = None) -> Config:
    """获取配置实例"""
    return Config.load_from_yaml(config_file)


# 全局配置
_config: Optional[Config] = None


def get_global_config() -> Config:
    """获取全局配置实例（懒加载）"""
    global _config
    if _config is None:
        _config = Config.load_from_yaml()
    return _config
