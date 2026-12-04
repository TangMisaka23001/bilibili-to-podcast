"""Data model for a B站 AI summary and the pure functions over it.

Nothing here touches the filesystem or the network: the dataclasses, the
timestamp formatters, and the two payload converters (to/from JSON) are the
contract every other module in this package builds on.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from bilibili_podcast.config import bilibili_link_prefix

#: 归一化总结的落盘文件名（幂等标记 + TTL 重试用）。
SUMMARY_FILE = "summary.json"
#: podcast:chapters 规格文件，供客户端章节列表使用。
CHAPTERS_FILE = "chapters.json"
CHAPTERS_VERSION = "1.2.0"

#: Apple Podcasts 对章节的硬性/建议要求（podcasters.apple.com/support/5482）：
#: 首章必须从 00:00:00 开始，标题不超过 45 字符，每小时不超过 6 章。
CHAPTER_TITLE_LIMIT = 45
MAX_CHAPTERS = 12


@dataclass(frozen=True)
class OutlineItem:
    """一个时间点上的内容摘要（秒）。"""

    start: int
    text: str


@dataclass(frozen=True)
class Chapter:
    """B站给出的一个章节：标题 + 起始秒 + 若干时间点摘要。"""

    start: int
    title: str
    items: tuple[OutlineItem, ...] = ()


@dataclass(frozen=True)
class Summary:
    source: str  # "bilibili-ai" | "none"
    summary: str = ""
    chapters: tuple[Chapter, ...] = ()
    code: int = 0
    fetched_at: str = ""

    @property
    def available(self) -> bool:
        return bool(self.summary or self.chapters)


def format_timestamp(seconds: int) -> str:
    """秒 → ``mm:ss`` / ``h:mm:ss``。"""
    seconds = max(0, int(seconds))
    hours, rest = divmod(seconds, 3600)
    minutes, secs = divmod(rest, 60)
    if hours:
        return f"{hours}:{minutes:02d}:{secs:02d}"
    return f"{minutes:02d}:{secs:02d}"


def format_clock(seconds: int) -> str:
    """秒 → ``HH:MM:SS``。

    Apple Podcasts 解析 episode description 里的章节时按这个格式识别，
    并且要求第一章写成 ``00:00:00``。
    """
    seconds = max(0, int(seconds))
    hours, rest = divmod(seconds, 3600)
    minutes, secs = divmod(rest, 60)
    return f"{hours:02d}:{minutes:02d}:{secs:02d}"


def public_chapters(
    summary: Summary,
    *,
    max_chapters: int = MAX_CHAPTERS,
    title_limit: int = CHAPTER_TITLE_LIMIT,
) -> tuple[Chapter, ...]:
    """客户端展示用的章节列表：首章归零、标题截断、数量收敛。

    B站给出的第一个章节通常在 1~20 秒，Apple Podcasts 会因此认为
    「首章不是 00:00:00」而不解析 description 里的章节，所以这里统一归零。
    """
    if not summary.chapters:
        return ()
    kept = list(summary.chapters[:max_chapters])
    out: list[Chapter] = []
    for index, chapter in enumerate(kept):
        title = chapter.title.strip()
        if len(title) > title_limit:
            title = title[: title_limit - 1].rstrip() + "…"
        start = 0 if index == 0 else chapter.start
        out.append(Chapter(start=start, title=title, items=chapter.items))
    return tuple(out)


def _as_int(value: Any) -> int:
    try:
        return max(0, int(value))
    except (TypeError, ValueError):
        return 0


def normalize(raw: dict, *, fetched_at: str) -> Summary:
    """把接口原始返回压成 Summary；无内容时退化为 source="none"。"""
    code = _as_int(raw.get("code"))
    model = raw.get("model_result") or {}
    text = (model.get("summary") or "").strip()

    chapters: list[Chapter] = []
    for part in model.get("outline") or []:
        if not isinstance(part, dict):
            continue
        title = (part.get("title") or "").strip()
        items = tuple(
            OutlineItem(
                start=_as_int(item.get("timestamp")), text=(item.get("content") or "").strip()
            )
            for item in (part.get("part_outline") or [])
            if isinstance(item, dict) and (item.get("content") or "").strip()
        )
        if not title and not items:
            continue
        chapters.append(Chapter(start=_as_int(part.get("timestamp")), title=title, items=items))
    chapters.sort(key=lambda chapter: chapter.start)

    if not text and not chapters:
        return Summary(source="none", code=code, fetched_at=fetched_at)
    return Summary(
        source="bilibili-ai",
        summary=text,
        chapters=tuple(chapters),
        code=code,
        fetched_at=fetched_at,
    )


def to_payload(summary: Summary) -> dict:
    return {
        "source": summary.source,
        "summary": summary.summary,
        "code": summary.code,
        "fetched_at": summary.fetched_at,
        "chapters": [
            {
                "start": chapter.start,
                "title": chapter.title,
                "items": [{"start": item.start, "text": item.text} for item in chapter.items],
            }
            for chapter in summary.chapters
        ],
    }


def from_payload(data: dict) -> Summary:
    chapters = tuple(
        Chapter(
            start=_as_int(chapter.get("start")),
            title=str(chapter.get("title") or ""),
            items=tuple(
                OutlineItem(start=_as_int(item.get("start")), text=str(item.get("text") or ""))
                for item in (chapter.get("items") or [])
                if isinstance(item, dict) and (item.get("text") or "").strip()
            ),
        )
        for chapter in (data.get("chapters") or [])
        if isinstance(chapter, dict)
    )
    return Summary(
        source=str(data.get("source") or "none"),
        summary=str(data.get("summary") or ""),
        chapters=chapters,
        code=_as_int(data.get("code")),
        fetched_at=str(data.get("fetched_at") or ""),
    )


def chapters_payload(summary: Summary, bv: str) -> dict:
    """podcast:chapters 规范要求的 JSON（startTime 秒 + 标题 + 可跳转链接）。

    内容与 description 里的章节列表保持一致，首章同样归零。
    """
    return {
        "version": CHAPTERS_VERSION,
        "chapters": [
            {
                "startTime": chapter.start,
                "title": chapter.title or format_timestamp(chapter.start),
                "url": f"{bilibili_link_prefix}{bv}?t={chapter.start}",
            }
            for chapter in public_chapters(summary)
        ],
    }
