"""Path and object-handle helpers shared by every feed builder.

Every path derives from one ``output_root``: a file's bucket key is exactly its
path relative to that root, so the public URL is ``RSS_URL_PREFIX + <rel path>``.
Keeping that invariant in one place is why this module has no path constants.
"""

from __future__ import annotations

from pathlib import Path

from bilibili_podcast import rss as _facade
from bilibili_podcast.store import StorePath

#: 根路径句柄。本地是 ``pathlib.Path``，对象存储是 ``S3Path``——两者支持
#: 同一套操作，所以本模块的代码在两种后端上完全一致。
Root = Path | StorePath

#: Directory name per feed kind. The same string is the R2 key prefix.
_KIND_DIR = {
    "season": "bilibili-season",
    "series": "bilibili-series",
    "new": "bilibili-new",
}


def _channel_dir(root: Root, kind: str, sid: str) -> Root:
    return root / _KIND_DIR[kind] / sid


def _rel(kind: str, *parts: str) -> str:
    return "/".join((_KIND_DIR[kind], *parts))


def _warm(root: Root, prefix: str) -> None:
    """把前缀下的对象大小批量拉进后端缓存。

    对象存储没有「目录」概念，逐个 ``stat()`` 会变成 N 次 head_object 往返；
    一次 ``list_objects`` 就能填满缓存，后续 ``is_file()`` / ``stat()`` 全部
    命中本地缓存。本地后端没有 ``store``，直接跳过。
    """
    store = getattr(root, "store", None)
    if store is None:
        return
    base = str(root).strip("/")
    store.list_objects(f"{base}/{prefix}" if base else prefix)


def _write_text(path: Root, text: str) -> None:
    """写文本文件：本地先建父目录，远端的 ``mkdir`` 是空操作。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _audio_path(root: Root, kind: str, sid: str, bv: str) -> Root:
    """Path of a BV's audio — the file an enclosure points at."""
    # ``AUDIO_FORMAT`` 经门面读取：测试会 patch ``rss.AUDIO_FORMAT``。
    return root / _rel(kind, sid, bv, f"{bv}.{_facade.AUDIO_FORMAT}")


def _has_audio(root: Root, kind: str, sid: str, bv: str) -> bool:
    """Whether the audio behind an enclosure really is on disk.

    A missing (or empty) audio file means every podcast client gets a 404 for
    that episode, so such a BV must not be published at all.
    """
    path = _audio_path(root, kind, sid, bv)
    try:
        return path.is_file() and path.stat().st_size > 0
    except OSError:
        return False
