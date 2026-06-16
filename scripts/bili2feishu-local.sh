#!/bin/bash
# Bili-fei - B 站视频转飞书文档 (本地 Whisper 版)
# 用法：./bili2feishu-local.sh [视频 URL] [选项]

set -e

# ==================== 配置 ====================

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_DIR="$(dirname "$SCRIPT_DIR")"
OUTPUT_DIR="$PROJECT_DIR/output"
LOG_DIR="$PROJECT_DIR/logs"

mkdir -p "$OUTPUT_DIR"/{videos,audio,transcripts,docs}
mkdir -p "$LOG_DIR"

LOG_FILE="$LOG_DIR/bili2feishu_$(date +%Y%m%d_%H%M%S).log"

# 转写方式：local (本地 Whisper) 或 groq (Groq API)
TRANSCRIBE_MODE="${TRANSCRIBE_MODE:-local}"

# ==================== 检查 ====================

check_deps() {
    local missing=()
    
    if ! command -v yt-dlp &> /dev/null; then
        missing+=("yt-dlp")
    fi
    
    if ! command -v ffmpeg &> /dev/null; then
        missing+=("ffmpeg")
    fi
    
    if ! command -v python3 &> /dev/null; then
        missing+=("python3")
    fi
    
    if [ "$TRANSCRIBE_MODE" = "local" ]; then
        # 检查本地 Whisper
        if ! python3 -c "import whisper" 2>/dev/null; then
            echo "⚠️  未安装 whisper，正在安装..."
            pip install openai-whisper -q
        fi
    else
        # 检查 Groq API
        if [ -z "$GROQ_API_KEY" ]; then
            echo "⚠️  GROQ_API_KEY 未设置，将使用本地 Whisper"
            TRANSCRIBE_MODE="local"
        fi
    fi
    
    if [ ${#missing[@]} -ne 0 ]; then
        echo "❌ 缺少依赖：${missing[*]}"
        echo "安装：brew install ${missing[*]}"
        exit 1
    fi
    
    echo "✅ 依赖检查通过 (转写方式：$TRANSCRIBE_MODE)"
}

# ==================== 步骤 ====================

download_video() {
    local url="$1"
    local output_path="$2"
    
    echo "📥 正在下载视频..."
    
    yt-dlp \
        -f "bestvideo[ext=mp4]+bestaudio[ext=m4a]/best[ext=mp4]/best" \
        -o "$output_path/%(title)s.%(ext)s" \
        --merge-output-format mp4 \
        "$url" \
        2>&1 | tee -a "$LOG_FILE"
    
    echo "✅ 视频下载完成"
}

extract_audio() {
    local video_file="$1"
    local output_file="$2"
    
    echo "🎙️ 正在提取音频..."
    
    ffmpeg -i "$video_file" \
        -vn \
        -acodec libmp3lame \
        -ab 128k \
        -ar 44100 \
        -y "$output_file" \
        2>&1 | tee -a "$LOG_FILE"
    
    echo "✅ 音频提取完成：$output_file"
}

transcribe_audio_local() {
    local audio_file="$1"
    local output_file="$2"
    local model="${3:-small}"
    
    echo "📝 正在转写音频 (本地 Whisper - $model 模型)..."
    
    python3 << PYTHON_SCRIPT
import whisper
import sys

audio_path = "$audio_file"
output_path = "$output_file"
model_name = "$model"

print(f"加载 Whisper 模型：{model_name}")
model = whisper.load_model(model_name)

print(f"开始转写：{audio_path}")
result = model.transcribe(audio_path, language="zh")

with open(output_path, "w", encoding="utf-8") as f:
    f.write(result["text"])

print(f"✅ 转写完成：{output_path}")
print(f"📊 识别语言：{result['language']}")
print(f"📝 文字长度：{len(result['text'])} 字符")
PYTHON_SCRIPT
    
    echo "✅ 本地转写完成"
}

transcribe_audio_groq() {
    local audio_file="$1"
    local output_file="$2"
    
    echo "📝 正在转写音频 (Groq API)..."
    
    python3 << PYTHON_SCRIPT
import os
from groq import Groq

client = Groq(api_key=os.environ.get("GROQ_API_KEY"))

audio_path = "$audio_file"
output_path = "$output_file"

print(f"使用 Groq Whisper 转写：{audio_path}")

with open(audio_path, "rb") as file:
    transcription = client.audio.transcriptions.create(
        file=(os.path.basename(audio_path), file.read()),
        model="whisper-large-v3",
        language="zh",
        response_format="text"
    )

with open(output_path, "w", encoding="utf-8") as f:
    f.write(transcription)

print(f"✅ 转写完成：{output_path}")
PYTHON_SCRIPT
    
    echo "✅ Groq 转写完成"
}

transcribe_audio() {
    if [ "$TRANSCRIBE_MODE" = "local" ]; then
        transcribe_audio_local "$1" "$2" "small"
    else
        transcribe_audio_groq "$1" "$2"
    fi
}

upload_to_feishu() {
    local text_file="$1"
    local title="$2"
    
    if [ -z "$FEISHU_APP_ID" ]; then
        echo "⚠️  飞书 API 未配置，跳过上传"
        echo "📁 文字稿：$text_file"
        return
    fi
    
    echo "📤 正在上传到飞书..."
    
    # (同原脚本)
    python3 << PYTHON_SCRIPT
import os
import requests

APP_ID = os.environ.get("FEISHU_APP_ID")
APP_SECRET = os.environ.get("FEISHU_APP_SECRET")

def get_tenant_token():
    url = "https://open.feishu.cn/open-apis/auth/v3/tenant_access_token/internal"
    payload = {"app_id": APP_ID, "app_secret": APP_SECRET}
    response = requests.post(url, json=payload)
    return response.json().get("tenant_access_token")

def create_doc(token, title, content):
    url = "https://open.feishu.cn/open-apis/docx/v1/documents"
    headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
    payload = {"title": title, "folder_token": "root"}
    response = requests.post(url, headers=headers, json=payload)
    doc_token = response.json().get("data", {}).get("document", {}).get("doc_token")
    if doc_token:
        update_doc_content(token, doc_token, content)
    return doc_token

def update_doc_content(token, doc_token, content):
    url = f"https://open.feishu.cn/open-apis/docx/v1/documents/{doc_token}/blocks/batch_append"
    headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
    blocks = [{"block_type": "text", "text": {"elements": [{"text_run": {"content": line + "\n"}}]}} for line in content.split("\n") if line.strip()]
    return requests.post(url, headers=headers, json={"blocks": blocks})

text_file = "$text_file"
title = "$title"

with open(text_file, "r", encoding="utf-8") as f:
    content = f.read()

token = get_tenant_token()
if token:
    doc_token = create_doc(token, title, content)
    if doc_token:
        print(f"✅ 飞书文档创建成功：{doc_token}")
    else:
        print("❌ 文档创建失败")
else:
    print("❌ Token 获取失败")
PYTHON_SCRIPT
}

process_video() {
    local url="$1"
    local timestamp=$(date +%Y%m%d_%H%M%S)
    local video_id=$(echo "$url" | grep -oP 'BV\w+' || echo "$timestamp")
    
    echo ""
    echo "🎬 处理视频：$video_id"
    echo "--------------------------------"
    
    local video_path="$OUTPUT_DIR/videos/$video_id.mp4"
    local audio_path="$OUTPUT_DIR/audio/$video_id.mp3"
    local transcript_path="$OUTPUT_DIR/transcripts/$video_id.txt"
    
    download_video "$url" "$OUTPUT_DIR/videos"
    
    local video_file=$(ls -t "$OUTPUT_DIR/videos"/*.mp4 2>/dev/null | head -1)
    if [ -z "$video_file" ]; then
        echo "❌ 未找到下载的视频文件"
        return 1
    fi
    
    extract_audio "$video_file" "$audio_path"
    transcribe_audio "$audio_path" "$transcript_path"
    
    local doc_title="B 站视频转写 - $video_id"
    upload_to_feishu "$transcript_path" "$doc_title"
    
    echo ""
    echo "✅ 视频处理完成：$video_id"
    echo "📁 输出:"
    echo "   视频：$video_path"
    echo "   音频：$audio_path"
    echo "   文字：$transcript_path"
}

# ==================== 主函数 ====================

main() {
    local url=""
    local batch_file=""
    
    while [[ $# -gt 0 ]]; do
        case $1 in
            --batch) batch_file="$2"; shift 2 ;;
            --groq) TRANSCRIBE_MODE="groq"; shift ;;
            --local) TRANSCRIBE_MODE="local"; shift ;;
            --help|-h)
                echo "用法：$0 [视频 URL] [选项]"
                echo ""
                echo "选项:"
                echo "  --local         使用本地 Whisper (免费)"
                echo "  --groq          使用 Groq API (收费)"
                echo "  --batch FILE    批量处理"
                echo "  --help, -h      显示帮助"
                echo ""
                echo "示例:"
                echo "  $0 https://www.bilibili.com/video/BV1xx411c7mD"
                echo "  $0 --local \"URL\""
                echo "  $0 --batch links.txt"
                exit 0
                ;;
            *) url="$1"; shift ;;
        esac
    done
    
    echo "🎬 Bili-fei - B 站视频转飞书文档"
    echo "================================"
    echo "转写方式：$TRANSCRIBE_MODE"
    echo ""
    
    check_deps
    
    if [ -n "$batch_file" ]; then
        echo "📋 批量模式：$batch_file"
        while IFS= read -r video_url; do
            [ -n "$video_url" ] && [[ ! "$video_url" =~ ^# ]] && process_video "$video_url"
        done < "$batch_file"
    elif [ -n "$url" ]; then
        process_video "$url"
    else
        echo "❌ 请提供视频 URL 或使用 --batch 参数"
        exit 1
    fi
    
    echo ""
    echo "🎉 全部完成！"
}

main "$@"
