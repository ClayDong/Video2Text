# Bili-Fei 项目规范

## 项目定位

B站视频 → 飞书文档的自动化工作流工具。核心能力：视频下载、音频提取、语音转文字、飞书上传。
同时提供独立的语音转写 Web 服务（FastAPI），支持外网访问。

## 技术栈

- Python 3.12 + FastAPI + uvicorn
- faster-whisper（本地语音转写，CTranslate2 后端，不依赖 torch 运行时）
- ffmpeg（音频提取/转码）
- yt-dlp（B站视频下载）
- Cloudflare Tunnel（内网穿透，固定域名 transcribe.example.com）
- 飞书开放平台 API

## 目录结构约定

```
Bili-fei/
├── src/bili2fei/        # 核心业务模块（每个 .py 一个领域）
│   ├── config.py         # 配置管理（.env + YAML 双层加载）
│   ├── transcriber.py    # 语音转写（工厂模式：local/groq/openai）
│   ├── audio.py          # 音频处理（ffmpeg 封装）
│   ├── downloader.py     # 视频下载
│   ├── feishu.py         # 飞书 API
│   └── ...
├── src/web_service.py    # 独立 Web 服务（FastAPI，含内嵌 HTML 前端）
├── config/config.yaml    # 主配置文件（YAML 覆盖 .env 默认值）
├── .env                  # 敏感配置（API Key、Token，不提交 git）
├── tools/                # 外部工具二进制
│   ├── cloudflared.exe   # Cloudflare Tunnel 客户端
│   ├── tunnel.yml        # Tunnel 配置（固定域名）
│   └── ffmpeg/           # ffmpeg 二进制
├── output/               # 运行时输出（audio/transcripts/videos/uploads）
├── start_transcribe.bat  # 一键启动服务（Web + Tunnel）
├── stop.bat              # 一键停止
└── docs/                 # 技术文档
```

## 配置加载优先级

1. 环境变量（最高优先级）
2. `.env` 文件（`load_dotenv` 加载，不覆盖已有环境变量）
3. `config/config.yaml`（YAML 值覆盖 .env 默认值）
4. 代码内默认值（最低优先级）

加载链：`get_global_config()` → `Config.load_from_yaml()` → `Config.load_from_env()` → `load_dotenv()`

## 关键设计决策

### torch 兼容方案
faster-whisper 的 ctranslate2 后端在 import 时会触发 `import torch`，但运行时不需要 torch。
当 torch DLL 损坏时（Windows 常见），transcriber.py 顶部提供 TorchStub 替代，
让 faster-whisper 正常加载。`_load_model()` 跳过 `is_torch_available()` 检查。

### 本地模型选择
- `<model-path>/faster-whisper-small` — 多语言，支持中文（当前使用）
- `<model-path>/faster-whisper-large-v3` — English-only，不支持中文
- `<model-path>/whisper-large-v3-turbo` — safetensors 格式，非 faster-whisper 格式

### VAD 过滤
`vad_filter=True` 在 faster-whisper 中可能把有效语音全部过滤掉（特别是中文音频），
当前默认 `vad_filter=False`。

## 运行命令

```bash
# 启动 Web 服务（默认端口 9000）
python src/web_service.py --port 9000

# 启动 Web 服务 + Cloudflare Quick Tunnel（临时域名）
python src/web_service.py --port 9000 --tunnel

# 一键启动（Web + 固定域名 Tunnel）
start_transcribe.bat

# 一键停止
stop.bat
```

## 编码规范

- 中文注释和文档，英文代码（变量名、函数名、commit message）
- 改完跑验证（test / lint / build），不要只改不验
- 密钥、token、密码不进代码，放 .env
- commit message 用英文，简洁描述变更意图
- git push 仅用于跨设备同步，不要自动执行
