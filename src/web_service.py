#!/usr/bin/env python3
"""
Bili-fei 语音转写 Web 服务

启动后局域网内其他设备可通过浏览器上传音频文件并获取转写结果。

用法：
    python src/web_service.py                  # 默认 0.0.0.0:8000
    python src/web_service.py --port 9000      # 指定端口
    python src/web_service.py --host 127.0.0.1 # 仅本机访问

依赖：
    pip install fastapi uvicorn python-multipart
"""

import os
import sys
import shutil
import tempfile
import time
import uuid
from pathlib import Path
from datetime import datetime
from typing import Optional

# 确保项目根目录在 sys.path
sys.path.insert(0, str(Path(__file__).parent.parent))

from fastapi import FastAPI, UploadFile, File, Form, Request
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.middleware.cors import CORSMiddleware
import uvicorn

from bili2fei.transcriber import TranscriberFactory, TranscriptionError
from bili2fei.audio import AudioProcessor
from bili2fei.config import get_global_config
from bili2fei.log_manager import get_global_logger
from bili2fei.error import ResourceError

# 并发限制：同时最多 3 个转录任务
_transcribe_semaphore = __import__('threading').Semaphore(3)

logger = get_global_logger()

app = FastAPI(title="语音转写服务", version="1.0.0")

# 允许跨域（方便前端调用）
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

# ── 全局组件 ──────────────────────────────────────────────────────
config = get_global_config()
audio_processor = AudioProcessor(config)

# 懒加载转写器（避免启动时因 API Key 缺失崩溃）
_transcriber = None
_transcriber_failed = False  # 标记上次初始化是否失败，允许重试


def get_transcriber():
    """获取转写器实例，初始化失败后允许重试"""
    global _transcriber, _transcriber_failed
    if _transcriber is not None and not _transcriber_failed:
        return _transcriber
    try:
        _transcriber = TranscriberFactory.create(config)
        _transcriber_failed = False
        logger.info("转写器初始化成功")
    except Exception as e:
        _transcriber_failed = True
        logger.error(f"转写器初始化失败: {e}")
        raise TranscriptionError(f"转写器初始化失败: {e}")


# ── 上传目录 ──────────────────────────────────────────────────────
UPLOAD_DIR = Path(config.system.output_dir) / "uploads"
UPLOAD_DIR.mkdir(parents=True, exist_ok=True)

# 支持的音频格式
SUPPORTED_FORMATS = {
    "audio/mpeg", "audio/mp3", "audio/wav", "audio/x-wav",
    "audio/mp4", "audio/m4a", "audio/x-m4a",
    "audio/ogg", "audio/webm", "audio/flac",
    "audio/aac", "audio/x-aac",
}


# ── HTML 页面 ─────────────────────────────────────────────────────
HTML_PAGE = r"""
<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>语音转写服务</title>
<style>
  * { box-sizing: border-box; margin: 0; padding: 0; }
  body { font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
         background: #0f0f0f; color: #e0e0e0; min-height: 100vh; }
  .container { max-width: 700px; margin: 0 auto; padding: 40px 20px; }
  h1 { font-size: 28px; text-align: center; margin-bottom: 8px; color: #fff; }
  .subtitle { text-align: center; color: #888; margin-bottom: 32px; font-size: 14px; }

  .card { background: #1a1a2e; border: 1px solid #2a2a3e; border-radius: 12px;
          padding: 24px; margin-bottom: 20px; }

  .mode-tabs { display: flex; gap: 8px; margin-bottom: 20px; }
  .mode-tab { flex: 1; padding: 10px; border: 1px solid #333; border-radius: 8px;
              background: transparent; color: #aaa; cursor: pointer; text-align: center;
              font-size: 14px; transition: all 0.2s; }
  .mode-tab.active { border-color: #6366f1; background: rgba(99,102,241,0.1); color: #fff; }
  .mode-tab:hover { border-color: #555; }

  .upload-area { border: 2px dashed #333; border-radius: 12px; padding: 40px 20px;
                 text-align: center; cursor: pointer; transition: all 0.2s;
                 margin-bottom: 16px; }
  .upload-area:hover, .upload-area.dragover { border-color: #6366f1; background: rgba(99,102,241,0.05); }
  .upload-area.has-file { border-style: solid; border-color: #22c55e; }

  .upload-icon { font-size: 40px; margin-bottom: 12px; }
  .upload-text { color: #888; font-size: 14px; }
  .upload-text strong { color: #6366f1; }
  .file-name { color: #22c55e; font-size: 14px; margin-top: 8px; display: none; }
  .file-name.show { display: block; }

  .language-select { display: flex; gap: 8px; margin-bottom: 16px; }
  .lang-btn { flex: 1; padding: 8px; border: 1px solid #333; border-radius: 6px;
              background: transparent; color: #aaa; cursor: pointer; font-size: 13px; }
  .lang-btn.selected { border-color: #6366f1; background: rgba(99,102,241,0.1); color: #fff; }

  .url-input { width: 100%; padding: 12px 16px; border: 1px solid #333; border-radius: 8px;
               background: #0f0f0f; color: #e0e0e0; font-size: 14px; outline: none; }
  .url-input:focus { border-color: #6366f1; }
  .url-hint { font-size: 12px; color: #666; margin-top: 6px; }

  .btn { width: 100%; padding: 14px; border: none; border-radius: 8px; font-size: 16px;
         font-weight: 600; cursor: pointer; transition: all 0.2s; }
  .btn-primary { background: #6366f1; color: #fff; }
  .btn-primary:hover:not(:disabled) { background: #5558e6; }
  .btn-primary:disabled { opacity: 0.5; cursor: not-allowed; }
  .btn-secondary { background: transparent; border: 1px solid #333; color: #aaa; margin-top: 8px; }
  .btn-secondary:hover { border-color: #555; color: #fff; }

  .status { margin-top: 16px; padding: 12px; border-radius: 8px; font-size: 14px; display: none; }
  .status.show { display: block; }
  .status.loading { background: rgba(99,102,241,0.1); border: 1px solid #6366f1; color: #a5b4fc; }
  .status.success { background: rgba(34,197,94,0.1); border: 1px solid #22c55e; color: #86efac; }
  .status.error { background: rgba(239,68,68,0.1); border: 1px solid #ef4444; color: #fca5a5; }

  .result-card { background: #1a1a2e; border: 1px solid #2a2a3e; border-radius: 12px;
                 padding: 24px; margin-top: 20px; display: none; }
  .result-card.show { display: block; }

  .result-header { display: flex; justify-content: space-between; align-items: center;
                   margin-bottom: 16px; padding-bottom: 12px; border-bottom: 1px solid #2a2a3e; }
  .result-meta { font-size: 12px; color: #666; }
  .result-text { color: #ccc; line-height: 1.8; font-size: 15px; max-height: 500px;
                 overflow-y: auto; white-space: pre-wrap; word-break: break-word; }
  .copy-btn { padding: 6px 14px; border: 1px solid #333; border-radius: 6px;
              background: transparent; color: #aaa; cursor: pointer; font-size: 12px; }
  .copy-btn:hover { border-color: #6366f1; color: #6366f1; }
  .copy-btn.copied { border-color: #22c55e; color: #22c55e; }

  .api-info { font-size: 12px; color: #555; text-align: center; margin-top: 24px; }
  .api-info code { background: #1a1a2e; padding: 2px 6px; border-radius: 4px; color: #6366f1; }

  .spinner { display: inline-block; width: 16px; height: 16px; border: 2px solid #6366f1;
             border-top-color: transparent; border-radius: 50%; animation: spin 0.8s linear infinite;
             margin-right: 8px; vertical-align: middle; }
  @keyframes spin { to { transform: rotate(360deg); } }
</style>
</head>
<body>
<div class="container">
  <h1>语音转写服务</h1>
  <div class="subtitle">上传音频文件或粘贴音频链接，自动转写为文字</div>

  <!-- 模式选择 -->
  <div class="mode-tabs">
    <button class="mode-tab active" onclick="switchMode('file')">上传文件</button>
    <button class="mode-tab" onclick="switchMode('url')">音频链接</button>
  </div>

  <!-- 文件上传模式 -->
  <div id="fileMode">
    <div class="card">
      <div class="upload-area" id="uploadArea" onclick="document.getElementById('fileInput').click()">
        <div class="upload-icon">&#127925;</div>
        <div class="upload-text">拖拽音频文件到此处，或 <strong>点击选择文件</strong></div>
        <div class="upload-text" style="margin-top:8px;font-size:12px;">支持 MP3 / WAV / M4A / FLAC / OGG / WebM</div>
        <div class="file-name" id="fileName"></div>
      </div>
      <input type="file" id="fileInput" accept="audio/*" style="display:none" onchange="onFileSelected(event)">

      <div class="language-select">
        <button class="lang-btn selected" onclick="selectLang('zh', this)">中文</button>
        <button class="lang-btn" onclick="selectLang('en', this)">English</button>
        <button class="lang-btn" onclick="selectLang('ja', this)">日本語</button>
        <button class="lang-btn" onclick="selectLang('auto', this)">自动检测</button>
      </div>

      <button class="btn btn-primary" id="submitBtn" disabled onclick="transcribeFile()">
        开始转写
      </button>
    </div>
  </div>

  <!-- URL 模式 -->
  <div id="urlMode" style="display:none;">
    <div class="card">
      <input class="url-input" id="urlInput" type="text" placeholder="粘贴音频文件直链...">
      <div class="url-hint">支持直链 .mp3 / .wav / .m4a 等音频文件</div>

      <div class="language-select">
        <button class="lang-btn selected" onclick="selectLang('zh', this)">中文</button>
        <button class="lang-btn" onclick="selectLang('en', this)">English</button>
        <button class="lang-btn" onclick="selectLang('ja', this)">日本語</button>
        <button class="lang-btn" onclick="selectLang('auto', this)">自动检测</button>
      </div>

      <button class="btn btn-primary" id="urlSubmitBtn" onclick="transcribeUrl()">
        开始转写
      </button>
    </div>
  </div>

  <!-- 状态提示 -->
  <div class="status" id="status"></div>

  <!-- 结果 -->
  <div class="result-card" id="resultCard">
    <div class="result-header">
      <div>
        <span style="color:#fff;font-weight:600;">转写结果</span>
        <span class="result-meta" id="resultMeta" style="margin-left:12px;"></span>
      </div>
      <button class="copy-btn" onclick="copyResult()">复制</button>
    </div>
    <div class="result-text" id="resultText"></div>
  </div>

  <div class="api-info">
    API 端点：<code>POST /transcribe</code> &nbsp;|&nbsp; <code>POST /transcribe/url</code> &nbsp;|&nbsp; <code>GET /health</code>
  </div>
</div>

<script>
let currentMode = 'file';
let currentLang = 'zh';
let selectedFile = null;

function switchMode(mode) {
  currentMode = mode;
  document.querySelectorAll('.mode-tab').forEach((t, i) => t.classList.toggle('active', (i === 0 && mode === 'file') || (i === 1 && mode === 'url')));
  document.getElementById('fileMode').style.display = mode === 'file' ? 'block' : 'none';
  document.getElementById('urlMode').style.display = mode === 'url' ? 'block' : 'none';
}

function selectLang(lang, el) {
  currentLang = lang;
  el.parentElement.querySelectorAll('.lang-btn').forEach(b => b.classList.remove('selected'));
  el.classList.add('selected');
}

const uploadArea = document.getElementById('uploadArea');
uploadArea.addEventListener('dragover', e => { e.preventDefault(); uploadArea.classList.add('dragover'); });
uploadArea.addEventListener('dragleave', () => uploadArea.classList.remove('dragover'));
uploadArea.addEventListener('drop', e => {
  e.preventDefault();
  uploadArea.classList.remove('dragover');
  const files = e.dataTransfer.files;
  if (files.length > 0) handleFile(files[0]);
});

function onFileSelected(e) { if (e.target.files.length > 0) handleFile(e.target.files[0]); }

function handleFile(file) {
  if (!file.type.startsWith('audio/') && !file.name.match(/\.(mp3|wav|m4a|flac|ogg|webm|aac)$/i)) {
    showStatus('不支持的音频格式，请选择 MP3 / WAV / M4A / FLAC / OGG / WebM 文件', 'error');
    return;
  }
  selectedFile = file;
  document.getElementById('fileName').textContent = file.name + ' (' + formatSize(file.size) + ')';
  document.getElementById('fileName').classList.add('show');
  uploadArea.classList.add('has-file');
  document.getElementById('submitBtn').disabled = false;
}

function formatSize(bytes) {
  if (bytes < 1024 * 1024) return (bytes / 1024).toFixed(1) + ' KB';
  return (bytes / (1024 * 1024)).toFixed(1) + ' MB';
}

function showStatus(msg, type) {
  const el = document.getElementById('status');
  el.textContent = msg;
  el.className = 'status ' + type + ' show';
}

function hideStatus() { document.getElementById('status').classList.remove('show'); }

async function transcribeFile() {
  if (!selectedFile) return;
  const btn = document.getElementById('submitBtn');
  btn.disabled = true;
  btn.innerHTML = '<span class="spinner"></span>转写中...';
  showStatus('正在转写，请稍候...', 'loading');

  const formData = new FormData();
  formData.append('file', selectedFile);
  formData.append('language', currentLang);

  try {
    const resp = await fetch('/transcribe', { method: 'POST', body: formData });
    const data = await resp.json();
    btn.innerHTML = '开始转写';
    btn.disabled = !selectedFile;

    if (resp.ok) {
      hideStatus();
      showResult(data.text, data.language, data.duration);
    } else {
      showStatus('转写失败：' + (data.detail || '未知错误'), 'error');
    }
  } catch (e) {
    btn.innerHTML = '开始转写';
    btn.disabled = !selectedFile;
    showStatus('请求失败：' + e.message, 'error');
  }
}

async function transcribeUrl() {
  const url = document.getElementById('urlInput').value.trim();
  if (!url) { showStatus('请输入音频链接', 'error'); return; }

  const btn = document.getElementById('urlSubmitBtn');
  btn.disabled = true;
  btn.innerHTML = '<span class="spinner"></span>下载并转写中...';
  showStatus('正在下载音频并转写，请稍候...', 'loading');

  try {
    const resp = await fetch('/transcribe/url', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({url: url, language: currentLang})
    });
    const data = await resp.json();
    btn.innerHTML = '开始转写';
    btn.disabled = false;

    if (resp.ok) {
      hideStatus();
      showResult(data.text, data.language, data.duration);
    } else {
      showStatus('转写失败：' + (data.detail || '未知错误'), 'error');
    }
  } catch (e) {
    btn.innerHTML = '开始转写';
    btn.disabled = false;
    showStatus('请求失败：' + e.message, 'error');
  }
}

function showResult(text, lang, duration) {
  document.getElementById('resultText').textContent = text;
  const meta = [];
  if (lang) meta.push('语言: ' + lang);
  if (duration) meta.push('时长: ' + Math.round(duration) + 's');
  meta.push('字数: ' + text.length);
  document.getElementById('resultMeta').textContent = meta.join(' | ');
  document.getElementById('resultCard').classList.add('show');
}

function copyResult() {
  const text = document.getElementById('resultText').textContent;
  navigator.clipboard.writeText(text).then(() => {
    const btn = document.querySelector('.copy-btn');
    btn.textContent = '已复制';
    btn.classList.add('copied');
    setTimeout(() => { btn.textContent = '复制'; btn.classList.remove('copied'); }, 2000);
  });
}
</script>
</body>
</html>
"""


# ── API 路由 ──────────────────────────────────────────────────────

@app.get("/", response_class=HTMLResponse)
async def index():
    """Web UI"""
    return HTMLResponse(content=HTML_PAGE)


@app.get("/health")
def health():
    """健康检查（含转写器状态、磁盘、内存）"""
    status = "ok"
    transcriber_status = "not_loaded"
    try:
        t = get_transcriber()
        transcriber_status = "ready"
    except Exception:
        status = "degraded"
        transcriber_status = "failed"

    # 磁盘空间检查
    import shutil
    disk_usage = shutil.disk_usage(UPLOAD_DIR)
    disk_free_mb = disk_usage.free / (1024 * 1024)
    disk_total_mb = disk_usage.total / (1024 * 1024)
    disk_usage_pct = disk_usage.used / disk_usage.total * 100

    if disk_free_mb < 500:
        status = "degraded"

    # 内存使用情况
    memory_info = {}
    try:
        import psutil
        mem = psutil.virtual_memory()
        memory_info = {
            "total_mb": round(mem.total / (1024 * 1024), 1),
            "available_mb": round(mem.available / (1024 * 1024), 1),
            "percent": mem.percent
        }
        if mem.percent > 90:
            status = "degraded"
    except ImportError:
        memory_info = {"note": "psutil not installed"}

    # 并发任务状态
    semaphore_info = {
        "max_concurrent": _transcribe_semaphore._value if hasattr(_transcribe_semaphore, '_value') else 3,
        "available": _transcribe_semaphore._value if hasattr(_transcribe_semaphore, '_value') else "unknown"
    }

    return {
        "status": status,
        "timestamp": datetime.now().isoformat(),
        "mode": config.transcribe.mode,
        "transcriber": transcriber_status,
        "disk": {
            "free_mb": round(disk_free_mb, 1),
            "total_mb": round(disk_total_mb, 1),
            "usage_pct": round(disk_usage_pct, 1)
        },
        "memory": memory_info,
        "concurrency": semaphore_info,
    }


@app.post("/transcribe")
def transcribe(
    file: UploadFile = File(...),
    language: str = Form("zh"),
):
    """
    上传音频文件进行转写

    - **file**: 音频文件（mp3/wav/m4a/flac/ogg/webm）
    - **language**: 语言代码（zh/en/ja/auto）
    """
    if not file.filename:
        return JSONResponse({"detail": "未选择文件"}, status_code=400)

    content_type = file.content_type or ""
    ext = Path(file.filename).suffix.lower()
    valid_exts = {".mp3", ".wav", ".m4a", ".flac", ".ogg", ".webm", ".aac", ".mp4"}

    if content_type not in SUPPORTED_FORMATS and ext not in valid_exts:
        return JSONResponse(
            {"detail": f"不支持的格式: {file.filename}，支持 MP3/WAV/M4A/FLAC/OGG/WebM"},
            status_code=400,
        )

    # 保存上传文件
    file_id = uuid.uuid4().hex[:8]
    original_name = Path(file.filename).stem
    safe_name = f"{original_name}_{file_id}{ext}"
    save_path = UPLOAD_DIR / safe_name

    try:
        content = file.file.read()
        save_path.write_bytes(content)
        logger.info(f"收到文件: {safe_name}, 大小: {len(content)} bytes")
    except Exception as e:
        return JSONResponse({"detail": f"文件保存失败: {e}"}, status_code=500)

    try:
        result = _do_transcribe(save_path, language)
        return {
            "text": result["text"],
            "language": result["language"],
            "duration": result["duration"],
            "file": str(save_path.stem),
        }
    finally:
        # 清理上传文件
        try:
            save_path.unlink(missing_ok=True)
        except Exception:
            pass


@app.post("/transcribe/url")
def transcribe_url(request: dict):
    """
    提供音频直链进行转写

    Body: {"url": "https://...", "language": "zh"}
    """
    url = request.get("url", "").strip()
    language = request.get("language", "zh")

    if not url:
        return JSONResponse({"detail": "缺少 url 参数"}, status_code=400)

    # 下载音频到临时文件
    import requests as req

    file_id = uuid.uuid4().hex[:8]
    # 尝试从 URL 推断扩展名
    url_path = url.split("?")[0]
    ext = Path(url_path).suffix.lower() or ".mp3"
    tmp_path = UPLOAD_DIR / f"url_{file_id}{ext}"

    try:
        logger.info(f"下载音频: {url}")
        resp = req.get(url, timeout=120, stream=True)
        resp.raise_for_status()
        with open(tmp_path, "wb") as f:
            for chunk in resp.iter_content(chunk_size=8192):
                f.write(chunk)
        logger.info(f"下载完成: {tmp_path.stat().st_size} bytes")
    except Exception as e:
        return JSONResponse({"detail": f"音频下载失败: {e}"}, status_code=400)

    try:
        result = _do_transcribe(tmp_path, language)
        return {
            "text": result["text"],
            "language": result["language"],
            "duration": result["duration"],
        }
    finally:
        try:
            tmp_path.unlink(missing_ok=True)
        except Exception:
            pass


def _do_transcribe(audio_path: Path, language: str) -> dict:
    """核心转写逻辑"""
    start = time.time()

    # 获取并发信号量，防止同时过多任务卡死
    acquired = _transcribe_semaphore.acquire(blocking=True, timeout=300)
    if not acquired:
        raise ResourceError("系统忙，请稍后再试（超时300s未获取并发信号量）")

    transcriber = get_transcriber()

    # 确保是 mp3 格式（Groq/OpenAI API 对格式有要求）
    if config.transcribe.mode in ("groq", "openai"):
        if audio_path.suffix.lower() != ".mp3":
            logger.info(f"转换音频为 mp3: {audio_path}")
            mp3_path = audio_path.with_suffix(".mp3")
            try:
                audio_processor.convert_audio(
                    audio_path, mp3_path, output_format="mp3"
                )
                audio_path = mp3_path
            except Exception as e:
                logger.warning(f"音频转换失败，尝试直接使用: {e}")

        # 如果文件超过 25MB，先压缩
        max_size = 25 * 1024 * 1024
        if audio_path.stat().st_size > max_size:
            logger.info(f"音频过大 ({audio_path.stat().st_size / 1024 / 1024:.1f}MB)，压缩中...")
            compressed = audio_path.parent / f"{audio_path.stem}_compressed.mp3"
            import subprocess

            subprocess.run(
                [
                    "ffmpeg",
                    "-y",
                    "-i",
                    str(audio_path),
                    "-acodec",
                    "mp3",
                    "-b:a",
                    "32k",
                    "-ac",
                    "1",
                    "-ar",
                    "16000",
                    str(compressed),
                ],
                capture_output=True,
                timeout=120,
            )
            if compressed.exists():
                audio_path = compressed

    try:
        result = transcriber.transcribe(audio_path, language=language)
    except TranscriptionError as e:
        raise
    finally:
        _transcribe_semaphore.release()
        # 清理转换/压缩产生的临时文件
        for tmp in audio_path.parent.glob(f"{audio_path.stem}*"):
            if tmp != audio_path:
                try:
                    tmp.unlink(missing_ok=True)
                except Exception:
                    pass

    elapsed = time.time() - start
    logger.info(f"转写完成: {len(result.text)} 字符, 耗时 {elapsed:.1f}s")

    return {
        "text": result.text,
        "language": result.language,
        "duration": result.duration if hasattr(result, "duration") else 0,
    }


# ── 异常处理 ──────────────────────────────────────────────────────

@app.exception_handler(TranscriptionError)
async def transcription_exception_handler(request: Request, exc: TranscriptionError):
    return JSONResponse({"detail": str(exc)}, status_code=500)


@app.exception_handler(Exception)
async def global_exception_handler(request: Request, exc: Exception):
    logger.error(f"未处理异常: {exc}", exc_info=True)
    return JSONResponse({"detail": f"服务内部错误: {exc}"}, status_code=500)


@app.on_event("startup")
async def startup_event():
    """启动时预热转写器（可选，失败不阻塞启动）"""
    try:
        get_transcriber()
        logger.info("转写器预热成功")
    except Exception as e:
        logger.warning(f"转写器预热失败（首次请求时会重试）: {e}")


# ── 启动入口 ──────────────────────────────────────────────────────

def start_cloudflare_tunnel(port: int) -> str:
    """启动 Cloudflare Quick Tunnel，返回公网 URL（无需注册、无需域名）"""
    # 查找 cloudflared
    local_cf = Path(__file__).parent.parent / "tools" / "cloudflared.exe"
    if local_cf.exists():
        cf_path = str(local_cf)
    else:
        cf_path = shutil.which("cloudflared")
        if not cf_path:
            print("错误: 未找到 cloudflared，请将 cloudflared.exe 放到 tools/ 目录或加入 PATH")
            print("下载地址: https://github.com/cloudflare/cloudflared/releases/latest")
            sys.exit(1)

    import subprocess, re

    logger.info(f"启动 Cloudflare Quick Tunnel -> localhost:{port}")

    # 先杀掉剩余的 cloudflared 进程
    try:
        import subprocess as _sp
        _sp.run(["taskkill", "/f", "/im", "cloudflared.exe"], capture_output=True, timeout=5)
        logger.info("已清理剩余 cloudflared 进程")
    except Exception:
        pass
    proc = subprocess.Popen(
        [cf_path, "tunnel", "--url", f"http://localhost:{port}", "--no-autoupdate"],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        encoding="utf-8",
        errors="ignore",
    )

    # 从输出中提取公网 URL（cloudflared 会输出 "https://xxx.trycloudflare.com"）
    public_url = None
    deadline = time.time() + 30  # 最多等 30 秒
    while time.time() < deadline:
        line = proc.stdout.readline()
        if not line and proc.poll() is not None:
            break
        match = re.search(r'(https://[a-z0-9-]+\.trycloudflare\.com)', line)
        if match:
            public_url = match.group(1)
            break

    if not public_url:
        print("错误: Cloudflare Tunnel 启动失败，未获取到公网 URL")
        proc.kill()
        sys.exit(1)

    logger.info(f"Cloudflare Tunnel 已建立: {public_url}")
    return public_url


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="语音转写 Web 服务")
    parser.add_argument("--host", default="0.0.0.0", help="绑定地址 (默认 0.0.0.0)")
    parser.add_argument("--port", type=int, default=8000, help="端口 (默认 8000)")
    parser.add_argument("--tunnel", action="store_true", help="启动 Cloudflare Tunnel 内网穿透（免费，无需注册）")
    args = parser.parse_args()

    # 加载 .env 文件
    try:
        from dotenv import load_dotenv
        load_dotenv(Path(__file__).parent.parent / ".env")
    except ImportError:
        pass

    import socket

    hostname = socket.gethostname()
    local_ip = socket.gethostbyname(hostname)

    public_url = None
    if args.tunnel:
        public_url = start_cloudflare_tunnel(args.port)

    # 构建启动信息
    lines = [
        "语音转写服务已启动",
        f"本机访问: http://127.0.0.1:{args.port}",
        f"局域网访问: http://{local_ip}:{args.port}",
    ]
    if public_url:
        lines.append(f"外网访问: {public_url}")
    lines += [
        "API: POST /transcribe | POST /transcribe/url | GET /health",
        f"转录模式: {config.transcribe.mode} | 模型: {Path(config.transcribe.whisper_model_path).name if config.transcribe.whisper_model_path else '自动下载'}",
    ]

    width = max(len(l) for l in lines) + 4
    border = "═" * width
    print(f"\n╔{border}╗")
    for l in lines:
        print(f"║  {l.ljust(width - 2)}║")
    print(f"╚{border}╝\n")

    # 使用 :: 同时监听 IPv4 和 IPv6（cloudflared 解析 localhost 优先走 IPv6）
    listen_host = args.host
    uvicorn.run(app, host=listen_host, port=args.port, log_level="info")