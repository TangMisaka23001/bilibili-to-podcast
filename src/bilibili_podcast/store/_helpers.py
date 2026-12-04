"""存储抽象层的内部辅助函数：glob 匹配、404 判定、对象元数据推导。"""

from __future__ import annotations

import fnmatch

from bilibili_podcast.storage import (
    CHAPTERS_CONTENT_TYPE,
    _cache_control,
    _content_type,
)


def _glob_match(pattern_parts: list[str], path_parts: list[str]) -> bool:
    """``pathlib`` 风格的 glob 匹配：``*`` 不跨目录分隔符。"""
    if not pattern_parts:
        return not path_parts
    head, rest = pattern_parts[0], pattern_parts[1:]
    if head == "**":
        # ``any`` 的生成器是惰性的：命中第一个 True 就停止，与原先的
        # ``for`` + ``return True`` 短路行为一致（实测 16 组用例的返回值与
        # 递归调用序列完全相同）。
        return any(_glob_match(rest, path_parts[i:]) for i in range(len(path_parts) + 1))
    if not path_parts:
        return False
    if not fnmatch.fnmatchcase(path_parts[0], head):
        return False
    return _glob_match(rest, path_parts[1:])


def _is_missing(exc: Exception) -> bool:
    response = getattr(exc, "response", None)
    if isinstance(response, dict):
        error = response.get("Error") or {}
        if str(error.get("Code", "")) in ("404", "NoSuchKey", "NotFound"):
            return True
        status = (response.get("ResponseMetadata") or {}).get("HTTPStatusCode")
        if status == 404:
            return True
    text = str(exc)
    return "404" in text or "Not Found" in text


def _content_type_for(key: str) -> str:
    """按 key 推导 Content-Type。

    ``storage._content_type`` 只把 ``/chapters.json``（带前导斜杠的完整
    后缀）认作章节文件；对象存储里的 key 没有前导斜杠，因此这里补一条
    兜底规则，避免顶层 ``chapters.json`` 落成普通 JSON。
    """
    if key.endswith("chapters.json"):
        return CHAPTERS_CONTENT_TYPE
    return _content_type(key)


def _cache_control_for(key: str) -> str:
    """按 key 推导 Cache-Control。"""
    return _cache_control(key)
