"""Key helpers, remote listing, and local-vs-remote content comparison.

Both directions of the mirror need to answer the same two questions — "what
does the bucket hold?" and "is my local copy already identical?" — so the
answers live here instead of being written twice.

``_md5`` is looked up through the package facade on every call: tests patch
``bilibili_podcast.storage._md5`` to observe whether hashing is skipped, and a
direct local reference would bypass that patch.
"""

from __future__ import annotations

import hashlib
import os

from botocore.client import BaseClient

from bilibili_podcast import storage as _facade
from bilibili_podcast.logger import get_logger
from bilibili_podcast.storage._metadata import _HASH_SIZE_LIMIT

logger = get_logger()

#: Intermediate download artefacts that must never be published. yt-dlp leaves
#: ``.part``/``.ytdl`` behind when a download dies mid-flight, and the
#: playurl fallback downloads into a ``.m4s`` segment before remuxing it.
#: Uploading those would put junk in the bucket — a truncated ``.m4s`` next
#: to the real ``.m4a`` — and every stale object is extra bytes to serve.
_INTERMEDIATE_SUFFIXES = (".part", ".ytdl", ".m4s")


def _is_intermediate(key: str) -> bool:
    """Whether a key is a download artefact rather than a publishable file."""
    return key.endswith(_INTERMEDIATE_SUFFIXES)


def _top_dir(key: str) -> str:
    return key.split("/", 1)[0] if "/" in key else ""


def _local_path(local_root: str, key: str) -> str:
    return os.path.join(local_root, key.replace("/", os.sep))


def _list_remote(client: BaseClient, bucket: str) -> dict[str, tuple[int, str]]:
    """key -> (size, etag)。ETag 单段上传时即 md5。"""
    remote: dict[str, tuple[int, str]] = {}
    paginator = client.get_paginator("list_objects_v2")
    for page in paginator.paginate(Bucket=bucket):
        for obj in page.get("Contents", []):
            remote[obj["Key"]] = (obj["Size"], obj.get("ETag", "").strip('"'))
    return remote


def _md5(path: str) -> str:
    """本地文件 md5 —— 只用于和 S3 单段上传的 ETag 比对，不是安全用途。"""
    # S3 单段上传的 ETag 定义为 md5，必须用同一算法才能比对；
    # 这里只做变更检测，不涉及任何安全用途。
    digest = hashlib.new("md5", usedforsecurity=False)
    try:
        with open(path, "rb") as handle:
            for block in iter(lambda: handle.read(1 << 20), b""):
                digest.update(block)
    except OSError:
        return ""
    return digest.hexdigest()


def _content_matches(local_path: str, remote_size: int, remote_etag: str) -> bool:
    """True when the local file is identical to the remote object.

    Size is the cheap first check. Small files are then compared by md5
    against the S3 ETag, because a one-character edit (a chapters.json first
    chapter going 1 -> 0) keeps the byte count the same. Objects uploaded in
    parts carry an ETag with a ``-<part>`` suffix and cannot be compared that
    way, so those fall back to "same size means unchanged".
    """
    try:
        local_size = os.path.getsize(local_path)
    except OSError:
        return False
    if local_size != remote_size:
        return False
    if local_size <= _HASH_SIZE_LIMIT and remote_etag and "-" not in remote_etag:
        return _facade._md5(local_path) == remote_etag
    return True
