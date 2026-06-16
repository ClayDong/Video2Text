# Bili-Fei 部署与运维

## 环境要求

| 依赖 | 版本 | 说明 |
|------|------|------|
| Python | 3.10+ | 推荐 3.12 |
| ffmpeg | 任意 | 音频处理，需在 PATH 中或放 `tools/ffmpeg/bin/` |
| faster-whisper | 0.10+ | 本地转写（CTranslate2 后端） |
| CTranslate2 | 4.x | faster-whisper 的推理引擎 |
| FastAPI | 0.100+ | Web 服务 |
| uvicorn | 0.23+ | ASGI 服务器 |
| python-dotenv | 1.0+ | .env 文件加载 |
| yt-dlp | 2024+ | B站视频下载 |
| cloudflared | latest | 内网穿透（可选） |

**不需要安装 torch**：faster-whisper 的 CTranslate2 后端独立运行，torch 仅在模型转换时需要。

## 安装步骤

### 1. 克隆项目

```bash
git clone <repository-url>
cd Bili-fei
```

### 2. 安装 Python 依赖

```bash
pip install -r requirements.txt

# 本地转写额外依赖
pip install faster-whisper ctranslate2
```

### 3. 准备本地模型

下载 faster-whisper 格式的多语言模型到 `D:\models\`：

```bash
# 方法 A：用 faster-whisper 自动下载（需要 HuggingFace 访问）
python -c "from faster_whisper import WhisperModel; WhisperModel('small', download_root='D:/models')"

# 方法 B：手动下载 CTranslate2 格式模型
# 从 https://huggingface.co/Systran 下载 faster-whisper-small
# 放到 D:/models/faster-whisper-small/
```

**模型文件结构**：
```
D:/models/faster-whisper-small/
├── config.json
├── model.bin          # CTranslate2 格式权重
├── tokenizer.json
└── vocabulary.txt     # 多语言版 vocab ≈ 51865
```

**验证模型是否为多语言版**：
```python
import json
vocab = json.load(open(r"D:\models\faster-whisper-small\vocabulary.json"))
print(f"vocab size: {len(vocab)}")  # 51865 = 多语言, 51866 = English-only
```

### 4. 配置 .env

```bash
cp .env.example .env
# 编辑 .env，至少配置：
#   TRANSCRIBE_MODE=local
#   WHISPER_MODEL_PATH=D:/models/faster-whisper-small
```

### 5. 配置 config.yaml

```bash
cp config/config.example.yaml config/config.yaml
# 确认 transcribe 段配置正确
```

### 6. 验证安装

```bash
# 测试 faster-whisper 加载
python -c "
import sys
class T:
    __spec__ = None
    __version__ = '0.0.0-stub'
    def __getattr__(s, n): return None
    def __bool__(s): return False
sys.modules['torch'] = T()

from faster_whisper import WhisperModel
m = WhisperModel(r'D:\models\faster-whisper-small', device='cpu', compute_type='int8', local_files_only=True)
print('OK')
"
```

---

## 启动服务

### 方式一：一键启动（推荐）

```bash
start_transcribe.bat
```

此脚本会：
1. 检查端口 9000 是否被占用，占用则自动清理
2. 启动 Python Web 服务（最小化窗口）
3. 启动 Cloudflare Named Tunnel（固定域名 transcribe.example.com）

### 方式二：手动启动

```bash
# 终端 1：启动 Web 服务
python src/web_service.py --port 9000

# 终端 2：启动 Cloudflare Tunnel（固定域名）
tools\cloudflared.exe tunnel --config tools\tunnel.yml run transcribe

# 或者用 Quick Tunnel（临时域名，无需配置）
python src/web_service.py --port 9000 --tunnel
```

### 方式三：仅本机使用

```bash
python src/web_service.py --host 127.0.0.1 --port 9000
```

---

## 停止服务

```bash
stop.bat
```

或手动：

```bash
# PowerShell
Get-Process -Name python -ErrorAction SilentlyContinue | Stop-Process -Force
Get-Process -Name cloudflared -ErrorAction SilentlyContinue | Stop-Process -Force
```

---

## Cloudflare Tunnel 配置

### Named Tunnel（固定域名）

**配置文件**：`tools/tunnel.yml`

```yaml
tunnel: transcribe
credentials-file: <project-root>\tools\transcribe-tunnel.json

ingress:
  - hostname: transcribe.example.com
    service: http://localhost:9000
  - service: http_status:404
```

**DNS 配置**（Cloudflare Dashboard）：

1. 登录 Cloudflare Dashboard → 选择域名 example.com
2. DNS → Records → Add Record
3. 类型：CNAME，名称：transcribe，目标：`<tunnel-id>.cfargotunnel.com`
4. 代理状态：Proxied（橙色云朵）

**Tunnel Token**：存储在 `.env` 的 `CLOUDFLARED_TUNNEL_TOKEN` 中。

### Quick Tunnel（临时域名）

无需任何配置，启动时加 `--tunnel` 参数即可获得 `xxx.trycloudflare.com` 临时域名。
每次重启域名会变。

---

## 生产环境加固

### 1. 限制 CORS

```python
# web_service.py
app.add_middleware(
    CORSMiddleware,
    allow_origins=["https://transcribe.example.com"],  # 限制为具体域名
    allow_methods=["POST", "GET"],
    allow_headers=["*"],
)
```

### 2. 添加 API 认证

```python
# 在 web_service.py 中添加 API Key 验证
from fastapi import Header, HTTPException

API_KEY = os.environ.get("TRANSCRIBE_API_KEY")

async def verify_api_key(x_api_key: str = Header(None)):
    if API_KEY and x_api_key != API_KEY:
        raise HTTPException(status_code=401, detail="Invalid API Key")
```

### 3. 文件大小限制

```python
# uvicorn 启动时限制请求体大小
uvicorn.run(app, host=args.host, port=args.port,
            limit_max_request_size=100 * 1024 * 1024)  # 100MB
```

### 4. 进程守护（pm2）

```bash
# 安装 pm2
npm install -g pm2

# 启动服务
pm2 start "python src/web_service.py --port 9000" --name bili-fei

# 启动 Tunnel
pm2 start "tools/cloudflared.exe tunnel --config tools/tunnel.yml run transcribe" --name bili-fei-tunnel

# 保存配置
pm2 save

# 设置开机自启
pm2 startup
```

### 5. 日志管理

服务日志输出到控制台（stdout）。如需持久化：

```bash
# pm2 自动管理日志
pm2 logs bili-fei

# 或重定向到文件
python src/web_service.py --port 9000 >> logs/service.log 2>&1
```

---

## 故障排查

### 端口被占用

```bash
# 查看占用端口的进程
netstat -ano | findstr :9000

# 杀死进程
taskkill /F /PID <PID>
```

### torch DLL 错误

**现象**：`OSError: [WinError 1114] DLL 初始化例程失败。Error loading c10.dll`

**方案**：transcriber.py 顶部已内置 TorchStub 自动处理。如果仍然报错，确认：
1. transcriber.py 顶部的 `try: import torch` 在所有其他 import 之前
2. 没有其他代码在 transcriber.py 之前 import torch

### 转写结果为空

**排查步骤**：
1. 检查模型是否为多语言版（vocab size = 51865）
2. 检查 `vad_filter` 是否为 False
3. 用测试脚本直接调用 faster-whisper 确认模型可用

### Tunnel 无法访问

**排查步骤**：
1. 确认本机服务正常：`curl http://127.0.0.1:9000/health`
2. 确认 cloudflared 进程在运行
3. 检查 DNS 记录：`nslookup transcribe.example.com`
4. 检查 Cloudflare Dashboard → Tunnel 状态是否为 Healthy

### 模型加载失败

**现象**：`faster-whisper 加载失败`

**排查步骤**：
1. 确认模型路径存在：`dir D:\models\faster-whisper-small`
2. 确认 model.bin 文件完整（small 约 500MB）
3. 确认 `local_files_only=True` 时不会尝试联网下载
4. 检查 compute_type：CPU 用 `int8`，GPU 用 `float16`

---

## 性能参考

| 模型 | 设备 | 量化 | 212秒音频转写时间 | 实时倍率 |
|------|------|------|-----------------|---------|
| faster-whisper-small | CPU | int8 | ~107s | ~2x |
| faster-whisper-large-v3 | CPU | int8 | ~300s+ | ~0.7x |
| faster-whisper-small | GPU | float16 | ~15s | ~14x |
| Groq API | Cloud | - | ~5s | ~42x |

**建议**：
- CPU 环境：用 small 模型，平衡速度和精度
- GPU 环境：用 large-v3 多语言版，精度最高
- 对速度要求高：用 Groq API（需网络，国内可能不稳定）
