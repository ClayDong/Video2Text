# Bili-Fei API 接口文档

## 服务信息

| 项目 | 值 |
|------|-----|
| 协议 | HTTP/HTTPS |
| 默认端口 | 9000 |
| 本机地址 | http://127.0.0.1:9000 |
| 局域网地址 | http://<内网IP>:9000 |
| 外网地址 | https://transcribe.example.com |
| 数据格式 | JSON |
| 字符编码 | UTF-8 |

---

## 接口列表

### 1. GET /

Web UI 页面（内嵌 HTML 前端）。

**响应**：`text/html` — 单页应用，支持文件上传和 URL 转写两种模式。

---

### 2. GET /health

健康检查，返回服务状态和当前转写模式。

**请求**：无参数

**响应**：

```json
{
  "status": "ok",
  "timestamp": "2026-06-11T00:15:15.123456",
  "mode": "local"
}
```

| 字段 | 类型 | 说明 |
|------|------|------|
| status | string | 固定 "ok" |
| timestamp | string | ISO 8601 时间戳 |
| mode | string | 当前转写模式：local / groq / openai |

**状态码**：200

---

### 3. POST /transcribe

上传音频文件进行语音转写。

**请求格式**：`multipart/form-data`

**参数**：

| 参数 | 类型 | 必填 | 说明 |
|------|------|------|------|
| file | File | 是 | 音频文件 |
| language | string | 否 | 语言代码，默认 "zh" |

**支持的语言代码**：

| 代码 | 语言 |
|------|------|
| zh | 中文 |
| en | 英文 |
| ja | 日文 |
| auto | 自动检测 |

**支持的音频格式**：

| 格式 | 扩展名 | Content-Type |
|------|--------|-------------|
| MP3 | .mp3 | audio/mpeg |
| WAV | .wav | audio/wav |
| M4A | .m4a | audio/m4a |
| FLAC | .flac | audio/flac |
| OGG | .ogg | audio/ogg |
| WebM | .webm | audio/webm |
| AAC | .aac | audio/aac |
| MP4 | .mp4 | audio/mp4 |

**成功响应**：

```json
{
  "text": "转写出的文字内容...",
  "language": "zh",
  "duration": 212.3,
  "file": "test_e0a0f307"
}
```

| 字段 | 类型 | 说明 |
|------|------|------|
| text | string | 转写文本（可能为空字符串） |
| language | string | 检测到的语言代码 |
| duration | float | 音频时长（秒），本地模式为最后一段结束时间 |
| file | string | 服务端文件标识（不含扩展名） |

**错误响应**：

```json
{
  "detail": "错误描述信息"
}
```

| 状态码 | 场景 |
|--------|------|
| 400 | 不支持的音频格式 |
| 500 | 转写失败（API Key 缺失、模型加载失败等） |

**示例**：

```bash
# curl
curl -X POST https://transcribe.example.com/transcribe \
  -F "file=@audio.mp3" \
  -F "language=zh"

# Python
import requests
with open("audio.mp3", "rb") as f:
    resp = requests.post(
        "http://127.0.0.1:9000/transcribe",
        files={"file": ("audio.mp3", f, "audio/mpeg")},
        data={"language": "zh"},
        timeout=300,
    )
    print(resp.json())
```

**注意事项**：
- 文件上传后转写完成会自动删除临时文件
- groq/openai 模式下，非 MP3 文件会自动转换为 MP3
- groq/openai 模式下，超过 25MB 的文件会自动压缩（32kbps mono 16kHz）
- 本地模式（faster-whisper）无文件大小限制，但大文件转写耗时较长
- CPU 模式下转写速度约为实时的 2x（212 秒音频约需 107 秒）

---

### 4. POST /transcribe/url

提供音频文件直链进行转写。服务端先下载音频，再转写。

**请求格式**：`application/json`

**参数**：

| 参数 | 类型 | 必填 | 说明 |
|------|------|------|------|
| url | string | 是 | 音频文件直链 URL |
| language | string | 否 | 语言代码，默认 "zh" |

**请求体**：

```json
{
  "url": "https://example.com/audio.mp3",
  "language": "zh"
}
```

**成功响应**：

```json
{
  "text": "转写出的文字内容...",
  "language": "zh",
  "duration": 180.5
}
```

| 字段 | 类型 | 说明 |
|------|------|------|
| text | string | 转写文本 |
| language | string | 检测到的语言代码 |
| duration | float | 音频时长（秒） |

**错误响应**：

```json
{
  "detail": "错误描述信息"
}
```

| 状态码 | 场景 |
|--------|------|
| 400 | 缺少 url 参数 / 音频下载失败 |
| 500 | 转写失败 |

**示例**：

```bash
# curl
curl -X POST https://transcribe.example.com/transcribe/url \
  -H "Content-Type: application/json" \
  -d '{"url": "https://example.com/audio.mp3", "language": "zh"}'

# Python
import requests
resp = requests.post(
    "http://127.0.0.1:9000/transcribe/url",
    json={"url": "https://example.com/audio.mp3", "language": "zh"},
    timeout=600,
)
print(resp.json())
```

**注意事项**：
- 下载超时 120 秒
- URL 必须是音频文件的直链（非网页链接）
- 如果 URL 无法推断扩展名，默认按 .mp3 处理

---

## 错误码参考

| 错误信息 | 原因 | 解决方案 |
|----------|------|---------|
| `未设置 GROQ_API_KEY 环境变量` | groq 模式缺少 API Key | 设置 .env 中的 GROQ_API_KEY 或切换为 local 模式 |
| `torch 不可用，无法使用本地 Whisper 转录` | torch 和 faster-whisper 都不可用 | 安装 faster-whisper 或修复 torch 环境 |
| `不支持的格式` | 上传了非音频文件 | 使用支持的音频格式 |
| `音频下载失败` | URL 不可达或非直链 | 确认 URL 是音频直链 |
| `faster-whisper 转录失败` | 模型加载或推理错误 | 检查模型路径和格式 |

---

## CORS 配置

服务默认允许所有来源的跨域请求：

```python
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)
```

生产环境建议限制 `allow_origins` 为具体域名。

---

## 超时建议

| 场景 | 建议超时 |
|------|---------|
| /health | 5 秒 |
| /transcribe（< 5 分钟音频） | 300 秒 |
| /transcribe（> 5 分钟音频） | 600 秒 |
| /transcribe/url | 600 秒（含下载时间） |
