# Bili-Fei 架构设计

## 系统总览

Bili-Fei 由两条独立工作流组成：

```
┌─────────────────────────────────────────────────────────┐
│  工作流 A：B站视频 → 飞书文档（CLI）                        │
│  main.py → downloader → audio → transcriber → feishu    │
└─────────────────────────────────────────────────────────┘

┌─────────────────────────────────────────────────────────┐
│  工作流 B：语音转写 Web 服务（独立运行）                     │
│  web_service.py (FastAPI) → transcriber                  │
│  外网访问: Cloudflare Tunnel → transcribe.example.com    │
└─────────────────────────────────────────────────────────┘
```

两条工作流共享 `bili2fei/` 核心模块，但可独立运行。

---

## 模块详解

### 1. config.py — 配置管理

**职责**：统一管理所有配置来源，提供类型安全的 Config 对象。

**加载链**：
```
get_global_config()
  └→ Config.load_from_yaml()        # 主入口
       ├→ Config.load_from_env()     # 先加载环境变量
       │    └→ load_dotenv(.env)     # 从 .env 文件填充 os.environ
       └→ YAML 覆盖                  # YAML 值覆盖 env 默认值
```

**优先级**（高→低）：环境变量 > .env 文件 > config.yaml > 代码默认值

**关键类**：
- `Config` — 顶层配置容器（dataclass）
- `TranscribeConfig` — 转写配置（mode/language/model/whisper_model_path）
- `DownloadConfig` — 下载配置
- `AudioConfig` — 音频配置
- `FeishuConfig` — 飞书配置
- `SystemConfig` — 系统配置

**注意**：`load_from_yaml()` 中 YAML 的 `transcribe` 段会整体覆盖 `load_from_env()` 的结果，
所以 `whisper_model_path` 必须同时在 YAML 中配置，否则会被置为 None。

### 2. transcriber.py — 语音转写

**职责**：将音频文件转为文字，支持多种后端。

**设计模式**：工厂模式 + 策略模式

```
BaseTranscriber (抽象基类)
  ├→ WhisperTranscriber   # 本地 faster-whisper / openai-whisper
  ├→ GroqTranscriber      # Groq API
  └→ OpenAITranscriber    # OpenAI API

TranscriberFactory.create(config)  # 根据 mode 创建对应实例
```

**torch 兼容方案**（重要）：

faster-whisper 依赖的 ctranslate2 在 import 时会触发 `import torch`，
但实际推理不需要 torch。当 Windows 上 torch DLL 损坏时（`c10.dll` 初始化失败），
transcriber.py 顶部注册 `TorchStub` 到 `sys.modules["torch"]`，绕过 DLL 加载。

```python
# transcriber.py 顶部
try:
    import torch
    _TORCH_REAL = True
except Exception:
    _stub = _TorchStub()  # __spec__=None, __version__="0.0.0-stub"
    sys.modules["torch"] = _stub
    _TORCH_REAL = False
```

**WhisperTranscriber 内部回退链**：
```
_load_model()
  ├→ faster-whisper (优先，CTranslate2 后端，CPU int8 量化)
  └→ openai-whisper (回退，需要完整 torch)
```

**工厂类检测逻辑**：
```
mode == "local"
  ├→ faster-whisper 可 import + 模型路径存在 → WhisperTranscriber
  ├→ torch 可用 → WhisperTranscriber
  └→ 都不可用 → 降级到 GroqTranscriber
mode == "groq"  → GroqTranscriber
mode == "openai" → OpenAITranscriber
```

**VAD 注意事项**：`vad_filter=True` 在 faster-whisper 中可能把中文语音全部过滤掉，
当前默认 `vad_filter=False`。

**本地模型格式**：

| 路径 | 格式 | 语言 | 备注 |
|------|------|------|------|
| `<model-path>/faster-whisper-small` | CTranslate2 (model.bin) | 多语言 | **当前使用** |
| `<model-path>/faster-whisper-large-v3` | CTranslate2 (model.bin) | English-only | vocab=51866 |
| `<model-path>/whisper-large-v3-turbo` | safetensors | 多语言 | 非 CTranslate2 格式 |

### 3. audio.py — 音频处理

**职责**：ffmpeg 封装，音频格式转换、静音裁剪、长音频分割。

**关键方法**：
- `convert_audio(input, output, format)` — 格式转换
- `crop_silence(input, output)` — 静音裁剪
- `split_audio(input, segment_duration)` — 长音频分割

**依赖**：ffmpeg 二进制（`tools/ffmpeg/` 或系统 PATH）

### 4. downloader.py — 视频下载

**职责**：基于 yt-dlp 下载 B站视频/音频。

**支持**：
- 单视频 URL
- 批量 URL 文件
- 音频优先下载（`--audio-only`）
- Cookies 登录态（高清视频需要）

### 5. feishu.py — 飞书 API

**职责**：飞书开放平台 API 封装，文档创建、上传、权限管理。

**认证**：App ID + App Secret → tenant_access_token

### 6. web_service.py — Web 服务

**职责**：独立的 FastAPI Web 服务，提供语音转写 HTTP API 和 Web UI。

**架构**：
```
浏览器 ──→ FastAPI (port 9000)
              ├→ GET  /           → 内嵌 HTML 前端
              ├→ GET  /health     → 健康检查
              ├→ POST /transcribe → 上传文件转写
              └→ POST /transcribe/url → URL 转写

外网用户 ──→ Cloudflare Tunnel ──→ localhost:9000
```

**懒加载**：转写器在首次请求时才初始化（避免启动时因 API Key 缺失崩溃）。

**文件处理流程**：
```
上传文件 → 保存到 output/uploads/ → 转写 → 返回结果 → 删除临时文件
```

**Cloudflare Tunnel 两种模式**：
1. `--tunnel` 参数：Quick Tunnel（临时 trycloudflare.com 域名，无需配置）
2. `start_transcribe.bat`：Named Tunnel（固定域名 transcribe.example.com，需 tunnel.yml）

### 7. log_manager.py — 日志管理

**职责**：统一日志格式，支持文件和控制台输出。

### 8. utils.py — 工具函数

**职责**：文件名清理、大小格式化、文件分割、重试装饰器、速率限制器。

---

## 数据流

### 工作流 A：B站视频 → 飞书文档

```
B站 URL
  │
  ▼
downloader.download(url)
  │ → output/videos/BVxxx.mp4
  ▼
audio.extract_audio(video)
  │ → output/audio/BVxxx.mp3
  ▼
transcriber.transcribe(audio)
  │ → TranscriptionResult(text, segments, language)
  ▼
feishu.create_doc(text)
  │ → 飞书文档 URL
  ▼
完成
```

### 工作流 B：Web 转写服务

```
POST /transcribe (file upload)
  │
  ▼
保存文件到 output/uploads/
  │
  ▼
[if groq/openai] 格式转换 + 大小压缩
  │
  ▼
transcriber.transcribe(file)
  │
  ▼
返回 JSON {text, language, duration}
  │
  ▼
删除临时文件
```

---

## 配置体系

### 环境变量（.env）

| 变量 | 说明 | 默认值 | 必填 |
|------|------|--------|------|
| `TRANSCRIBE_MODE` | 转写模式 local/groq/openai | local | 否 |
| `WHISPER_MODEL_PATH` | 本地模型路径 | <model-path>/faster-whisper-small | 否 |
| `TRANSCRIBE_LANGUAGE` | 转写语言 | zh | 否 |
| `GROQ_API_KEY` | Groq API Key | - | groq 模式必填 |
| `OPENAI_API_KEY` | OpenAI API Key | - | openai 模式必填 |
| `FEISHU_APP_ID` | 飞书应用 ID | - | 飞书功能必填 |
| `FEISHU_APP_SECRET` | 飞书应用密钥 | - | 飞书功能必填 |
| `FEISHU_FOLDER_TOKEN` | 飞书文件夹 Token | root | 否 |
| `CLOUDFLARED_TUNNEL_TOKEN` | Cloudflare Tunnel Token | - | 固定域名必填 |

### config.yaml 结构

```yaml
download:
  quality: best          # 视频质量
  with_danmaku: false    # 下载弹幕
  max_connections: 8     # 最大连接数
  retry_times: 5         # 重试次数
  timeout: 120           # 超时秒数

transcribe:
  mode: local            # 转写模式
  language: zh           # 语言
  model: small           # 模型名称
  whisper_model_path: "<model-path>/faster-whisper-small"  # 本地模型路径
  temperature: 0.0       # 采样温度
  crop_duration: 600     # 长音频分割长度（秒）

feishu:
  timeout: 30
  retry_times: 3
  rate_limit: 10

system:
  debug: false
  log_level: INFO
  output_dir: output
  temp_dir: temp
  clean_temp: true
```

---

## 已知限制与踩坑记录

### 1. torch DLL 损坏
**现象**：`OSError: [WinError 1114] DLL 初始化例程失败。Error loading c10.dll`
**原因**：Windows 上 Anaconda 安装的 torch 与系统 DLL 冲突
**方案**：TorchStub 替代（见 transcriber.py 顶部），faster-whisper 运行时不需要 torch

### 2. faster-whisper-large-v3 是 English-only
**现象**：`The current model is English-only but the language parameter is set to 'zh'`
**原因**：<model-path>/faster-whisper-large-v3 的 vocab=51866（English-only），多语言版 vocab=51865
**方案**：使用 faster-whisper-small（多语言版）

### 3. VAD 过滤把中文全部过滤
**现象**：转写结果为空，但 info.language 正确检测为 zh
**原因**：faster-whisper 的 Silero VAD 模型对中文音频过于激进
**方案**：`vad_filter=False`

### 4. YAML 覆盖 .env 配置
**现象**：.env 设了 TRANSCRIBE_MODE=local 但实际用 groq
**原因**：`load_from_yaml()` 中 YAML 的 transcribe 段整体覆盖了 load_from_env() 的结果
**方案**：确保 YAML 和 .env 配置一致；YAML 中必须包含 whisper_model_path 字段

### 5. Cloudflare Tunnel DNS 解析延迟
**现象**：新配置的域名 DNS_PROBE_FINISHED_NXDOMAIN
**原因**：Cloudflare DNS 记录未正确配置或传播延迟
**方案**：在 Cloudflare Dashboard → DNS → 添加 CNAME 记录指向 tunnel
