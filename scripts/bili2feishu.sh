#!/bin/bash
# Bili-fei - B 站视频转飞书文档
# 用法：./bili2feishu.sh [视频 URL] [选项]

set -e

# ==================== 配置 ====================

# 目录配置
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_DIR="$(dirname "$SCRIPT_DIR")"
OUTPUT_DIR="$PROJECT_DIR/output"
LOG_DIR="$PROJECT_DIR/logs"

# 创建目录
mkdir -p "$OUTPUT_DIR"/{videos,audio,transcripts,docs}
mkdir -p "$LOG_DIR"

# 日志文件
LOG_FILE="$LOG_DIR/bili2feishu_$(date +%Y%m%d_%H%M%S).log"

# 环境变量检查
check_env() {
    local missing=()
    
    if [ -z "$GROQ_API_KEY" ]; then
        missing+=("GROQ_API_KEY")
    fi
    
    if [ -z "$FEISHU_APP_ID" ] || [ -z "$FEISHU_APP_SECRET" ]; then
        echo "⚠️  飞书 API 未配置，将跳过文档上传步骤"
    fi
    
    if [ ${#missing[@]} -ne 0 ]; then
        echo "❌ 缺少环境变量：${missing[*]}"
        echo "请设置：export ${missing[0]}=your_key"
        exit 1
    fi
    
    echo "✅ 环境检查通过"
}

# 依赖检查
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
    
    if [ ${#missing[@]} -ne 0 ]; then
        echo "❌ 缺少依赖：${missing[*]}"
        echo "安装方法："
        echo "  brew install ${missing[*]}  # macOS"
        echo "  或 pip install ${missing[*]}"
        exit 1
    fi
    
    echo "✅ 依赖检查通过"
}

# 步骤 1: 下载视频
download_video() {
    local url="$1"
    local output_path="$2"
    
    echo "📥 正在下载视频..."
    echo "URL: $url"
    echo "输出：$output_path"
    
    yt-dlp \
        -f "bestvideo[ext=mp4]+bestaudio[ext=m4a]/best[ext=mp4]/best" \
        -o "$output_path/%(title)s.%(ext)s" \
        --merge-output-format mp4 \
        "$url" \
        2>&1 | tee -a "$LOG_FILE"
    
    echo "✅ 视频下载完成"
}

# 步骤 2: 提取音频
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

# 步骤 3: 语音转文字 (使用 Groq Whisper)
transcribe_audio() {
    local audio_file="$1"
    local output_file="$2"
    
    echo "📝 正在转写音频..."
    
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
    
    echo "✅ 文字转写完成"
}

# 步骤 4: 上传到飞书
upload_to_feishu() {
    local text_file="$1"
    local title="$2"
    
    if [ -z "$FEISHU_APP_ID" ]; then
        echo "⚠️  飞书 API 未配置，跳过上传步骤"
        echo "📁 文字稿已保存到：$text_file"
        return
    fi
    
    echo "📤 正在上传到飞书..."
    
    python3 << PYTHON_SCRIPT
import os
import requests
from datetime import datetime

# 飞书 API 配置
APP_ID = os.environ.get("FEISHU_APP_ID")
APP_SECRET = os.environ.get("FEISHU_APP_SECRET")

# 获取 Tenant Access Token
def get_tenant_token():
    url = "https://open.feishu.cn/open-apis/auth/v3/tenant_access_token/internal"
    payload = {
        "app_id": APP_ID,
        "app_secret": APP_SECRET
    }
    response = requests.post(url, json=payload)
    result = response.json()
    return result.get("tenant_access_token")

# 创建云文档
def create_doc(token, title, content):
    url = "https://open.feishu.cn/open-apis/docx/v1/documents"
    headers = {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json"
    }
    payload = {
        "title": title,
        "folder_token": "root"
    }
    response = requests.post(url, headers=headers, json=payload)
    result = response.json()
    doc_token = result.get("data", {}).get("document", {}).get("doc_token")
    
    if doc_token:
        # 更新文档内容
        update_doc_content(token, doc_token, content)
    
    return doc_token

# 更新文档内容
def update_doc_content(token, doc_token, content):
    url = f"https://open.feishu.cn/open-apis/docx/v1/documents/{doc_token}/blocks/batch_append"
    headers = {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json"
    }
    
    # 将文本转换为飞书文档块
    blocks = []
    for line in content.split("\n"):
        if line.strip():
            blocks.append({
                "block_type": "text",
                "text": {
                    "elements": [{
                        "text_run": {
                            "content": line + "\n"
                        }
                    }]
                }
            })
    
    payload = {"blocks": blocks}
    response = requests.post(url, headers=headers, json=payload)
    return response.json()

# 主流程
text_file = "$text_file"
title = "$title"

with open(text_file, "r", encoding="utf-8") as f:
    content = f.read()

print(f"获取飞书 Token...")
token = get_tenant_token()

if not token:
    print("❌ 获取 Token 失败")
    exit(1)

print(f"创建文档：{title}")
doc_token = create_doc(token, title, content)

if doc_token:
    print(f"✅ 文档创建成功！")
    print(f"📄 文档 Token: {doc_token}")
    print(f"🔗 查看链接：https://bytedance.feishu.cn/docx/{doc_token}")
else:
    print("❌ 文档创建失败")
PYTHON_SCRIPT
}

# 主函数
main() {
    local url=""
    local batch_file=""
    
    # 解析参数
    while [[ $# -gt 0 ]]; do
        case $1 in
            --batch)
                batch_file="$2"
                shift 2
                ;;
            --help|-h)
                echo "用法：$0 [视频 URL] [选项]"
                echo ""
                echo "选项:"
                echo "  --batch FILE    批量处理（从文件读取 URL 列表）"
                echo "  --help, -h      显示帮助"
                echo ""
                echo "示例:"
                echo "  $0 https://www.bilibili.com/video/BV1xx411c7mD"
                echo "  $0 --batch links.txt"
                exit 0
                ;;
            *)
                url="$1"
                shift
                ;;
        esac
    done
    
    echo "🎬 Bili-fei - B 站视频转飞书文档"
    echo "================================"
    echo ""
    
    # 检查
    check_env
    check_deps
    
    # 处理单个视频或批量
    if [ -n "$batch_file" ]; then
        echo "📋 批量模式：$batch_file"
        while IFS= read -r video_url; do
            if [ -n "$video_url" ] && [[ ! "$video_url" =~ ^# ]]; then
                process_video "$video_url"
            fi
        done < "$batch_file"
    elif [ -n "$url" ]; then
        process_video "$url"
    else
        echo "❌ 请提供视频 URL 或使用 --batch 参数"
        echo "使用 --help 查看帮助"
        exit 1
    fi
    
    echo ""
    echo "🎉 全部完成！"
}

# 处理单个视频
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
    
    # 步骤 1: 下载
    download_video "$url" "$OUTPUT_DIR/videos"
    
    # 步骤 2: 提取音频
    local video_file=$(ls -t "$OUTPUT_DIR/videos"/*.mp4 | head -1)
    extract_audio "$video_file" "$audio_path"
    
    # 步骤 3: 转写
    transcribe_audio "$audio_path" "$transcript_path"
    
    # 步骤 4: 上传飞书
    local doc_title="B 站视频转写 - $video_id"
    upload_to_feishu "$transcript_path" "$doc_title"
    
    echo ""
    echo "✅ 视频处理完成：$video_id"
    echo "📁 输出文件:"
    echo "   视频：$video_path"
    echo "   音频：$audio_path"
    echo "   文字：$transcript_path"
}

# 运行
main "$@"
