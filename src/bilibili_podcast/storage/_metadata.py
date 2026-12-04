"""Shared S3 object metadata: content types, cache headers, client factory.

Both directions of the mirror (upload in :mod:`bilibili_podcast.storage.sync`
and download in :mod:`bilibili_podcast.storage.pull`) need the same metadata
rules and the same client, so they live here rather than being duplicated.
"""

from __future__ import annotations

import mimetypes
import os

from boto3.session import Session
from botocore.client import BaseClient

#: Fallback types for extensions a minimal container's mime.types may not know.
_MIME_OVERRIDES = {
    ".m4a": "audio/mp4",
    ".m4s": "audio/iso.segment",
    ".opus": "audio/ogg",
    ".webp": "image/webp",
}
_IMMUTABLE_SUFFIXES = (".m4a", ".mp3", ".opus", ".jpg", ".png", ".webp")

#: Podcasting 2.0 要求章节文件用这个 type（不是普通的 application/json）。
CHAPTERS_KEY_SUFFIX = "/chapters.json"
CHAPTERS_CONTENT_TYPE = "application/json+chapters"

#: 小于该体积的文件在「大小相同」时再比对内容哈希。S3 对单段上传的 ETag
#: 就是文件 md5，所以能和本地 md5 直接比。小文件（RSS/JSON/HTML）常出现
#: 「改一个字符、字节数不变」的情况，只比 Size 会漏掉更新。
_HASH_SIZE_LIMIT = 1 << 20  # 1 MiB


def make_s3_client(
    access_key: str,
    secret_key: str,
    endpoint_url: str,
) -> BaseClient:
    return Session().client(
        service_name="s3",
        aws_access_key_id=access_key,
        aws_secret_access_key=secret_key,
        endpoint_url=endpoint_url,
    )


def _content_type(key: str) -> str:
    if key.endswith(CHAPTERS_KEY_SUFFIX):
        return CHAPTERS_CONTENT_TYPE
    ext = os.path.splitext(key)[1].lower()
    return _MIME_OVERRIDES.get(ext) or mimetypes.guess_type(key)[0] or "application/octet-stream"


def _cache_control(key: str) -> str:
    if key.endswith(_IMMUTABLE_SUFFIXES):
        return "public, max-age=31536000, immutable"
    return "max-age=300"


def _upload_args(key: str) -> dict[str, str]:
    return {"ContentType": _content_type(key), "CacheControl": _cache_control(key)}
