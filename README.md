# Bili-Fei

> B站视频 → 飞书文档自动化工作流 + 语音转写 Web 服务

[![Python](https://img.shields.io/badge/Python-3.10%2B-blue)](https://www.python.org/)
[![License](https://img.shields.io/badge/License-MIT-green)](LICENSE)

---

## 功能特性

- **📥 B站视频下载** — 高清视频/音频下载，支持批量处理
- **🎵 音频提取** — 基于 ffmpeg 的高质量音轨提取
- **🎙️ 语音转文字** — 支持多种后端：本地 faster-whisper / Groq API / OpenAI API
- **📝 飞书文档上传** — 自动创建飞书文档，支持富文本格式
- **🌐 Web 转写服务** — 浏览器上传音频即可转写，支持内网穿透外网访问

---

## 快速开始

### 1. 安装

```bash
git clone <repository-url>
cd Bili-fei
pip install -r requirements.txt

# 本地转写额外依赖（可选）
pip install faster-whisper ctranslate2
```

### 2. 配置

```bash
# 复制环境变量模板并编辑
cp .env.example .env

# 至少配置转写模式
# TRANSCRIBE_MODE=local
# WHISPER_MODEL_PATH=D:/models/faster-whisper-small

# 复制配置文件模板
cp config/config.example.yaml config/config.yaml
```

### 3. 准备模型（local 模式需要）

将 faster-whisper 多语言模型下载到本地路径（如 `D:\models\faster-whisper-small\`）。

> 多语言版 vocab size = 51865，English-only 版 = 51866。下载时注意区分。

### 4. 启动

```bash
# 一键启动（Web 服务 + 可选 Tunnel）
start_transcribe.bat

# 或手动启动
python src/web_service.py --port 9000
```

### 5. CLI 使用

```bash
# 下载并转写单个视频
python src/bili2fei/main.py "https://www.bilibili.com/video/BVxxx" --audio-only

# 批量处理
python src/bili2fei/main.py --batch urls.txt
```

---

## 转写模式对比

| 模式 | 后端 | 速度 | 费用 | 网络要求 |
|------|------|------|------|---------|
| `local` | faster-whisper (本地) | CPU ~2x 实时 | 免费 | 无 |
| `groq` | Groq Cloud API | ~42x 实时 | 免费额度 | 需外网 |
| `openai` | OpenAI Whisper API | ~20x 实时 | 付费 | 需外网 |

**推荐**：国内用户用 `local` 模式，免费且无需网络。

---

## API 概览

| 方法 | 路径 | 说明 |
|------|------|------|
| GET | `/` | Web UI 页面 |
| GET | `/health` | 健康检查 |
| POST | `/transcribe` | 上传音频文件转写 |
| POST | `/transcribe/url` | 通过 URL 转写 |

详细 API 文档见 [docs/api-reference.md](docs/api-reference.md)。

---

## 项目结构

```
Bili-fei/
├── src/
│   ├── bili2fei/              # 核心业务模块
│   │   ├── config.py           # 配置管理（.env + YAML 双层加载）
│   │   ├── transcriber.py      # 语音转写（工厂模式）
│   │   ├── audio.py            # 音频处理（ffmpeg 封装）
│   │   ├── downloader.py       # 视频下载（yt-dlp）
│   │   ├── feishu.py           # 飞书 API 封装
│   │   ├── main.py             # CLI 入口
│   │   ├── utils.py            # 工具函数
│   │   ├── error.py            # 错误处理与重试机制
│   │   ├── log_manager.py      # 日志管理
│   │   ├── progress_tracker.py # 进度持久化
│   │   └── watchdog.py         # 看门狗进程监控
│   └── web_service.py          # FastAPI Web 服务
├── config/
│   ├── config.example.yaml     # 配置模板
│   └── config.yaml             # 本地配置（不提交 git）
├── docs/
│   ├── architecture.md         # 架构设计文档
│   ├── api-reference.md        # API 接口文档
│   └── deployment.md           # 部署运维指南
├── tools/
│   ├── cloudflared.exe         # 内网穿透客户端
│   ├── tunnel.yml              # Tunnel 配置模板
│   └── daemon.ps1              # 守护进程脚本
├── scripts/                    # 辅助脚本
├── tests/                      # 单元测试
├── .env.example                # 环境变量模板
├── .gitignore
├── requirements.txt
├── start_transcribe.bat        # 一键启动脚本
├── stop.bat                    # 停止脚本
└── README.md
```

## 配置体系

配置加载优先级（高 → 低）：

1. **环境变量** — 最高优先级
2. **`.env` 文件** — `python-dotenv` 加载
3. **`config/config.yaml`** — YAML 配置
4. **代码内默认值** — 最低优先级

### 环境变量说明

| 变量 | 说明 | 默认值 | 必填 |
|------|------|--------|------|
| `TRANSCRIBE_MODE` | 转写模式：local / groq / openai | local | 否 |
| `WHISPER_MODEL_PATH` | 本地模型路径 | — | local 模式推荐 |
| `TRANSCRIBE_LANGUAGE` | 转写语言 | zh | 否 |
| `GROQ_API_KEY` | Groq API Key | — | groq 模式必填 |
| `OPENAI_API_KEY` | OpenAI API Key | — | openai 模式必填 |
| `FEISHU_APP_ID` | 飞书应用 ID | — | 飞书功能必填 |
| `FEISHU_APP_SECRET` | 飞书应用密钥 | — | 飞书功能必填 |
| `FEISHU_FOLDER_TOKEN` | 飞书文件夹 Token | root | 否 |
| `CLOUDFLARED_TUNNEL_TOKEN` | Cloudflare Tunnel Token | — | Tunnel 必填 |

---

## 文档

| 文档 | 说明 |
|------|------|
| [CLAUDE.md](CLAUDE.md) | 项目规范与 AI 协作入口 |
| [docs/architecture.md](docs/architecture.md) | 架构设计、模块详解、踩坑记录 |
| [docs/api-reference.md](docs/api-reference.md) | API 接口文档 |
| [docs/deployment.md](docs/deployment.md) | 部署、运维、故障排查 |
| [CONTRIBUTING.md](CONTRIBUTING.md) | 贡献指南 |

---

## 注意事项

1. **隐私安全**：`.env` 含敏感信息（API Key、Token 等），已加入 `.gitignore`，**切勿提交**
2. **飞书权限**：确保飞书应用有 `docx:document` 和 `drive:drive` 相关权限
3. **B站下载**：高清视频可能需要登录 Cookies
4. **torch 不需要**：faster-whisper 使用 CTranslate2 后端，不依赖 torch 运行时
5. **VAD 过滤**：中文音频建议关闭 VAD（`vad_filter=False`），否则可能过滤掉有效语音

---

## 许可证

[MIT License](LICENSE)

Copyright (c) 2026 ClayDong
