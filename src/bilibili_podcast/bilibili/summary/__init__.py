"""B站 AI 总结：抓取、归一化、落盘，并把章节内嵌进音频。

按职责拆成五个子模块：``_model``（数据结构与渲染规则）、``_store``（读写
summary.json / chapters.json）、``_fetch``（调 B站接口）、``_embed``（ffmpeg
写章节轨）、``_summarize``（单视频编排）。

本模块是公开入口。``subprocess`` 与 ``fetch_conclusion`` 也在这里 re-export，
这是刻意的：测试用 ``monkeypatch.setattr(mod.subprocess, "run", ...)`` 和
``monkeypatch.setattr(mod, "fetch_conclusion", ...)`` 打这两个符号，
``_embed`` / ``_summarize`` 必须在**调用时**经由本包属性查找它们，patch 才能
到达调用点（见两个子模块的 docstring）。因此导入顺序不能调换：先 re-export，
再让子模块经 ``_facade`` 取值。
"""

from __future__ import annotations

import subprocess

from bilibili_podcast.bilibili.summary._embed import EMBED_MARKER, embed_chapters
from bilibili_podcast.bilibili.summary._fetch import fetch_conclusion
from bilibili_podcast.bilibili.summary._model import (
    CHAPTER_TITLE_LIMIT,
    CHAPTERS_FILE,
    CHAPTERS_VERSION,
    MAX_CHAPTERS,
    SUMMARY_FILE,
    Chapter,
    OutlineItem,
    Summary,
    chapters_payload,
    format_clock,
    format_timestamp,
    from_payload,
    normalize,
    public_chapters,
    to_payload,
)
from bilibili_podcast.bilibili.summary._store import PathLike, load_summary, write_summary
from bilibili_podcast.bilibili.summary._summarize import RETRY_AFTER_DAYS, summarize_video

__all__ = [
    "CHAPTERS_FILE",
    "CHAPTERS_VERSION",
    "CHAPTER_TITLE_LIMIT",
    "EMBED_MARKER",
    "MAX_CHAPTERS",
    "RETRY_AFTER_DAYS",
    "SUMMARY_FILE",
    "Chapter",
    "OutlineItem",
    "PathLike",
    "Summary",
    "chapters_payload",
    "embed_chapters",
    "fetch_conclusion",
    "format_clock",
    "format_timestamp",
    "from_payload",
    "load_summary",
    "normalize",
    "public_chapters",
    "subprocess",
    "summarize_video",
    "to_payload",
    "write_summary",
]
