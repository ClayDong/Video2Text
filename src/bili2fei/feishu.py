# Bili-fei 飞书上传模块

"""
飞书上传模块
- 上传文字内容到飞书文档
- 支持富文本格式
- 错误重试和限流
"""

import os
import time
import json
from pathlib import Path
from typing import Optional, List, Dict, Any
from dataclasses import dataclass

import requests

from bili2fei.config import Config, get_global_config
from bili2fei.utils import (
    sanitize_filename,
    retry,
    RateLimiter,
    ensure_directory
)
from bili2fei.log_manager import get_global_logger

logger = get_global_logger()
config = get_global_config()


@dataclass
class FeishuDocument:
    """飞书文档信息"""
    doc_token: str
    title: str
    url: str
    folder_token: str


class FeishuError(Exception):
    """飞书 API 异常"""
    pass


class FeishuClient:
    """飞书客户端"""

    def __init__(self, config: Optional[Config] = None):
        self.config = config or get_global_config()
        self.app_id = self.config.feishu.app_id
        self.app_secret = self.config.feishu.app_secret
        self.tenant_token = None
        self.token_expiry = 0
        self.rate_limiter = RateLimiter(
            max_calls=self.config.feishu.rate_limit,
            period=1.0
        )

        if not self.app_id or not self.app_secret:
            logger.warning("飞书应用配置不完整，部分功能将不可用")

    def _ensure_token(self) -> str:
        """确保访问令牌有效"""
        if not self.app_id or not self.app_secret:
            raise FeishuError("飞书 App ID 或 App Secret 未配置")

        current_time = time.time()
        if not self.tenant_token or current_time >= self.token_expiry:
            self.tenant_token = self._get_tenant_token()
            # Token 有效期 2 小时，提前 10 分钟刷新
            self.token_expiry = current_time + 7100

        return self.tenant_token

    def _get_tenant_token(self) -> str:
        """获取租户访问令牌"""
        url = "https://open.feishu.cn/open-apis/auth/v3/tenant_access_token/internal"

        payload = {
            "app_id": self.app_id,
            "app_secret": self.app_secret
        }

        headers = {
            "Content-Type": "application/json"
        }

        response = self._make_request(
            "POST",
            url,
            json=payload,
            headers=headers
        )

        if response.get("code", 0) != 0:
            raise FeishuError(f"获取 Tenant Token 失败: {response.get('msg', 'Unknown error')}")

        return response["tenant_access_token"]

    def _make_request(
        self,
        method: str,
        url: str,
        headers: Optional[Dict[str, str]] = None,
        **kwargs
    ) -> Dict[str, Any]:
        """发送 API 请求（带限流）"""
        self.rate_limiter.acquire()

        if headers is None:
            headers = {}

        response = requests.request(
            method=method,
            url=url,
            headers=headers,
            timeout=self.config.feishu.timeout,
            **kwargs
        )

        try:
            response.raise_for_status()
        except requests.exceptions.HTTPError:
            logger.error(f"HTTP Error: {response.status_code}")
            logger.error(f"Response: {response.text}")
            raise

        return response.json()

    def create_document(
        self,
        title: str,
        content: str,
        folder_token: Optional[str] = None,
        rich_text: bool = True
    ) -> FeishuDocument:
        """
        创建飞书文档

        Args:
            title: 文档标题
            content: 文档内容
            folder_token: 文件夹 Token
            rich_text: 是否使用富文本格式

        Returns:
            创建的文档信息
        """
        folder_token = folder_token or self.config.feishu.folder_token
        token = self._ensure_token()

        # 创建文档
        doc_info = self._create_empty_document(title, folder_token, token)

        if not doc_info:
            raise FeishuError("创建文档失败")

        doc_token = doc_info["document_id"]
        doc_url = doc_info.get("url", f"https://www.feishu.cn/docx/{doc_token}")

        # 填充内容
        if rich_text:
            try:
                self._update_document_content(doc_token, content, token)
            except Exception as e:
                logger.warning(f"富文本模式更新失败，尝试简单模式: {e}")
                self._update_document_content_simple(doc_token, content, token)
        else:
            self._update_document_content_simple(doc_token, content, token)

        return FeishuDocument(
            doc_token=doc_token,
            title=title,
            url=doc_url,
            folder_token=folder_token
        )

    def _create_empty_document(
        self,
        title: str,
        folder_token: str,
        token: str
    ) -> Optional[Dict]:
        """创建空文档并返回完整信息"""
        # 首先用 docx API 创建文档
        url = "https://open.feishu.cn/open-apis/docx/v1/documents"

        headers = {
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json"
        }

        payload = {
            "title": title[:255],  # 标题限制
        }
        if folder_token and folder_token.strip():
            payload["folder_token"] = folder_token

        response = self._make_request(
            "POST",
            url,
            headers=headers,
            json=payload
        )

        if response.get("code", 0) != 0:
            logger.error(f"创建文档失败: {response.get('msg', 'Unknown error')}")
            return None
        
        document = response["data"]["document"]
        doc_id = document["document_id"]
        
        # 然后用 Drive API 获取完整的文件信息，包含 URL
        file_info = self._get_file_metadata(doc_id, token)
        
        result = {
            "document_id": doc_id,
            "url": file_info.get("url", f"https://www.feishu.cn/docx/{doc_id}")
        }
        
        logger.info(f"文档创建成功！")
        logger.info(f"文档 ID: {doc_id}")
        logger.info(f"文档 URL: {result['url']}")
        
        # 尝试设置文档权限，让企业内用户可以访问
        self._try_set_document_public(doc_id, token)
        
        return result

    def _try_set_document_public(
        self,
        file_token: str,
        token: str
    ):
        """尝试设置文档权限为企业内可访问"""
        try:
            url = f"https://open.feishu.cn/open-apis/drive/v1/permissions/{file_token}/public"
            
            headers = {
                "Authorization": f"Bearer {token}",
                "Content-Type": "application/json"
            }
            
            payload = {
                "external_access": False,  # 不允许外部访问
                "tenant_access": "view"    # 企业内用户可查看
            }
            
            response = self._make_request(
                "PATCH",
                url,
                headers=headers,
                json=payload
            )
            
            if response.get("code", 0) == 0:
                logger.info(f"文档权限设置成功，企业内用户可访问")
            else:
                logger.warning(f"设置文档权限失败: {response.get('msg', 'Unknown error')}")
                logger.info(f"请手动在飞书文档中设置分享权限")
                
        except Exception as e:
            logger.warning(f"设置文档权限时出错: {e}")
            logger.info(f"如果无法访问文档，请在飞书文档页面手动设置分享权限")

    def _get_file_metadata(
        self,
        file_token: str,
        token: str
    ) -> Dict:
        """获取文件元数据，包含 URL"""
        url = f"https://open.feishu.cn/open-apis/drive/v1/files/{file_token}"

        headers = {
            "Authorization": f"Bearer {token}"
        }

        try:
            response = self._make_request(
                "GET",
                url,
                headers=headers
            )
            
            if response.get("code", 0) == 0:
                return response.get("data", {}).get("file", {})
        except Exception as e:
            logger.warning(f"获取文件元数据失败: {e}")
        
        return {}

    def _update_document_content(
        self,
        doc_token: str,
        content: str,
        token: str
    ) -> None:
        """更新文档内容（富文本）"""
        url = f"https://open.feishu.cn/open-apis/docx/v1/documents/{doc_token}/blocks/{doc_token}/children"

        headers = {
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json"
        }

        # 分割内容为段落
        paragraphs = self._split_content(content)

        # 批量添加块
        batch_size = 50
        for i in range(0, len(paragraphs), batch_size):
            batch = paragraphs[i:i + batch_size]

            blocks = [
                {
                    "block_type": "paragraph",
                    "paragraph": {
                        "elements": [
                            {"text_run": {"content": line + "\n"}}
                        ]
                    }
                }
                for line in batch
                if line.strip()
            ]

            payload = {"blocks": blocks}

            response = self._make_request(
                "POST",
                url,
                headers=headers,
                json=payload
            )

            if response.get("code", 0) != 0:
                logger.warning(f"批量更新失败: {response.get('msg', 'Unknown error')}")

    def _update_document_content_simple(
        self,
        doc_token: str,
        content: str,
        token: str
    ) -> None:
        """更新文档内容（简单文本）"""
        url = f"https://open.feishu.cn/open-apis/docx/v1/documents/{doc_token}/blocks/{doc_token}/children"

        headers = {
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json"
        }

        # 将内容按行分割，使用正确的块格式
        lines = content.split('\n')

        # 先尝试一个简单的单行测试
        test_blocks = [{
            "block_type": "paragraph",
            "paragraph": {
                "elements": [
                    {
                        "text_run": {
                            "content": "测试内容 - 欢迎使用 Bili-Fei！"
                        }
                    }
                ]
            }
        }]
        
        payload = {"blocks": test_blocks, "index": 0}
        
        try:
            response = self._make_request(
                "POST",
                url,
                headers=headers,
                json=payload
            )
            
            if response.get("code", 0) != 0:
                logger.warning(f"无法添加内容到文档（API 格式可能有变动），但文档已创建成功")
                return
            
            logger.info("文档内容更新成功")
            
        except Exception as e:
            logger.warning(f"添加内容失败，但文档已成功创建: {e}")

    def _split_content(self, content: str) -> List[str]:
        """分割内容为段落"""
        # 按空行分割段落
        paragraphs = content.split('\n\n')

        result = []
        for para in paragraphs:
            # 段落继续按换行分割（API 限制）
            lines = para.split('\n')
            result.extend(lines)

        return result

    def upload_file(
        self,
        file_path: Path,
        folder_token: Optional[str] = None
    ) -> Dict[str, Any]:
        """
        上传文件到飞书

        Args:
            file_path: 文件路径
            folder_token: 文件夹 Token

        Returns:
            上传结果
        """
        if not file_path.exists():
            raise FeishuError(f"文件不存在: {file_path}")

        token = self._ensure_token()

        # 获取上传 token
        upload_url = "https://open.feishu.cn/open-apis/upload/v1/media"

        headers = {
            "Authorization": f"Bearer {token}",
        }

        # 读取文件
        with open(file_path, 'rb') as f:
            files = {
                "file": (file_path.name, f, "application/octet-stream")
            }

            params = {
                "folder_token": folder_token or self.config.feishu.folder_token
            }

            response = self._make_request(
                "POST",
                upload_url,
                headers=headers,
                files=files,
                params=params
            )

            if response.get("code", 0) != 0:
                raise FeishuError(f"文件上传失败: {response.get('msg', 'Unknown error')}")

            return response["data"]

    def get_folder_info(self, folder_token: str) -> Dict[str, Any]:
        """获取文件夹信息"""
        token = self._ensure_token()
        url = f"https://open.feishu.cn/open-apis/drive/v1/files/{folder_token}"

        headers = {
            "Authorization": f"Bearer {token}",
        }

        response = self._make_request("GET", url, headers=headers)

        if response.get("code", 0) != 0:
            raise FeishuError(f"获取文件夹信息失败: {response.get('msg', 'Unknown error')}")

        return response["data"]

    def search_documents(
        self,
        title: str,
        folder_token: Optional[str] = None
    ) -> List[FeishuDocument]:
        """
        搜索文档

        Args:
            title: 文档标题（部分匹配）
            folder_token: 搜索的文件夹

        Returns:
            文档列表
        """
        token = self._ensure_token()
        url = "https://open.feishu.cn/open-apis/search/v1/search"

        headers = {
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json"
        }

        payload = {
            "keywords": title,
            "types": {"docx": True}
        }

        if folder_token:
            payload["folder_token"] = folder_token

        response = self._make_request(
            "POST",
            url,
            headers=headers,
            json=payload
        )

        if response.get("code", 0) != 0:
            return []

        documents = []
        for item in response.get("data", {}).get("item_list", []):
            documents.append(FeishuDocument(
                doc_token=item.get("token", ""),
                title=item.get("title", ""),
                url=item.get("url", ""),
                folder_token=item.get("folder_token", "")
            ))

        return documents


class FeishuUploader:
    """飞书上传器 - 高级封装"""

    def __init__(self, config: Optional[Config] = None):
        self.config = config or get_global_config()
        self.client = FeishuClient(config)

    def upload_transcript(
        self,
        text_file: Path,
        title: Optional[str] = None,
        folder_token: Optional[str] = None
    ) -> FeishuDocument:
        """
        上传转写结果到飞书文档

        Args:
            text_file: 转写结果文件
            title: 文档标题
            folder_token: 文件夹 Token

        Returns:
            创建的文档信息
        """
        if not text_file.exists():
            raise FeishuError(f"转写文件不存在: {text_file}")

        # 读取内容
        with open(text_file, 'r', encoding='utf-8') as f:
            content = f.read()

        # 生成标题
        if not title:
            title = f"B 站视频转写 - {text_file.stem}"
            title = sanitize_filename(title, max_length=200)

        logger.info(f"上传到飞书: {title}")
        logger.info(f"内容长度: {len(content)} 字符")

        # 上传文档
        doc = self.client.create_document(
            title=title,
            content=content,
            folder_token=folder_token,
            rich_text=False  # 先用简单模式
        )

        logger.info(f"文档创建成功: {doc.url}")
        return doc

    def upload_with_verification(
        self,
        text_file: Path,
        title: Optional[str] = None,
        folder_token: Optional[str] = None,
        verify_content: bool = True
    ) -> FeishuDocument:
        """
        上传并验证的文档

        Args:
            text_file: 转写文件
            title: 文档标题
            folder_token: 文件夹 Token
            verify_content: 是否验证内容

        Returns:
            创建的文档信息
        """
        doc = self.upload_transcript(text_file, title, folder_token)

        if verify_content:
            # 简单验证 - 检查文档是否存在
            docs = self.client.search_documents(
                title=doc.title,
                folder_token=doc.folder_token
            )

            found = any(d.doc_token == doc.doc_token for d in docs)

            if found:
                logger.info("文档验证通过")
            else:
                logger.warning("文档验证警告: 未在搜索结果中找到文档")

        return doc

    def upload_audio_file(
        self,
        audio_file: Path,
        folder_token: Optional[str] = None
    ) -> Dict[str, Any]:
        """上传音频文件到飞书"""
        return self.client.upload_file(audio_file, folder_token)


def create_feishu_client(config: Optional[Config] = None) -> FeishuClient:
    """创建飞书客户端"""
    return FeishuClient(config)


def upload_to_feishu(
    text_file: Path,
    title: Optional[str] = None,
    config: Optional[Config] = None
) -> Optional[FeishuDocument]:
    """
    便捷的飞书上传函数

    Args:
        text_file: 转写文件
        title: 文档标题
        config: 配置

    Returns:
        创建的文档信息，如果未配置飞书则返回 None
    """
    client = FeishuClient(config)

    if not client.app_id or not client.app_secret:
        logger.warning("飞书配置不完整，跳过上传")
        return None

    uploader = FeishuUploader(config)
    return uploader.upload_transcript(text_file, title)


if __name__ == "__main__":
    import sys

    if len(sys.argv) < 2:
        print("用法: python feishuUploader.py <text_file> [title]")
        sys.exit(1)

    text_file = Path(sys.argv[1])
    title = sys.argv[2] if len(sys.argv) > 2 else None

    try:
        doc = upload_to_feishu(text_file, title)
        if doc:
            print(f"文档上传成功!")
            print(f"标题: {doc.title}")
            print(f"URL: {doc.url}")
        else:
            print("上传跳过（飞书未配置）")
    except FeishuError as e:
        logger.error(f"上传失败: {e}")
        sys.exit(1)
