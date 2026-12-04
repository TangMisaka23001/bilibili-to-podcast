"""Item-level rendering: one ``<item>`` per publishable BV.

A BV is published only when it is actually playable. Both scanners below apply
the same gate — ``meta.json`` must exist *and* the audio file must be on disk —
because a missing audio means every podcast client gets a 404 for that episode.
"""

from __future__ import annotations

from string import Template

from bilibili_podcast import rss as _facade
from bilibili_podcast.bilibili.summary import (
    CHAPTERS_FILE,
    Summary,
    format_timestamp,
    load_summary,
    public_chapters,
)
from bilibili_podcast.logger import get_logger
from bilibili_podcast.rss._data import (
    _load_video_meta,
    _load_videos,
    _timestamp_to_date,
    _xml_escape,
)
from bilibili_podcast.rss._paths import (
    Root,
    _audio_path,
    _channel_dir,
    _has_audio,
    _rel,
    _warm,
)
from bilibili_podcast.xml_template import item_template

logger = get_logger()

#: Container -> MIME type for ``<enclosure type>``. A wrong value makes some
#: clients hand the file to the wrong demuxer, so it must follow AUDIO_FORMAT.
_AUDIO_MIME = {
    "m4a": "audio/mp4",
    "mp3": "audio/mpeg",
    "opus": "audio/ogg",
    "flac": "audio/flac",
}

#: description 里给章节明细的字数预算，超出后只保留章节标题。
_DESCRIPTION_BUDGET = 1200


def _audio_mime() -> str:
    # ``AUDIO_FORMAT`` 经门面读取：测试会 patch ``rss.AUDIO_FORMAT``。
    return _AUDIO_MIME.get(_facade.AUDIO_FORMAT.lower(), "application/octet-stream")


def _description_with_summary(bv: str, summary: Summary) -> str:
    """AI 总结 + 章节 + 原视频链接。

    章节行用 ``MM:SS 标题``（首章 00:00）——小宇宙、Spotify 等客户端按这个
    格式解析 show notes 里的时间戳；小时以上自动写成 ``H:MM:SS``。
    要点行不带行首时间戳，避免被当成额外章节。
    """
    parts: list[str] = []
    if summary.summary:
        parts.append(summary.summary)

    chapters = public_chapters(summary)
    if chapters:
        lines = ["章节"]
        budget = _DESCRIPTION_BUDGET
        for chapter in chapters:
            lines.append(f"{format_timestamp(chapter.start)} {chapter.title}".rstrip())
            budget -= len(lines[-1])
            for item in chapter.items:
                detail = f"  · {item.text}"
                if budget - len(detail) < 0:
                    break
                lines.append(detail)
                budget -= len(detail)
        parts.append("\n".join(lines))

    # ``bilibili_link_prefix`` 经门面读取：测试会 patch ``rss.bilibili_link_prefix``。
    parts.append(f"原视频：{_facade.bilibili_link_prefix}{bv}")
    parts.append("（总结与章节由 B站 AI 生成）")
    return "\n\n".join(parts)


def _render_item(
    root: Root,
    kind: str,
    sid: str,
    bv: str,
    video_meta: dict,
    summary: Summary | None = None,
) -> str:
    rel_audio = _rel(kind, sid, bv, f"{bv}.{_facade.AUDIO_FORMAT}")
    local_audio = _audio_path(root, kind, sid, bv)
    length = local_audio.stat().st_size if local_audio.exists() else 0

    description = video_meta.get("desc", "")
    chapters_tag = ""
    if summary is not None and summary.available:
        description = _description_with_summary(bv, summary)
        if public_chapters(summary):
            rel_chapters = _rel(kind, sid, bv, CHAPTERS_FILE)
            chapters_tag = (
                f'\n<podcast:chapters url="{_facade.RSS_URL_PREFIX}{rel_chapters}"'
                f' type="application/json+chapters"/>'
            )

    return Template(item_template).substitute(
        {
            "title": _xml_escape(video_meta.get("title", bv)),
            "description": _xml_escape(description),
            "image": _xml_escape(video_meta.get("pic", "")),
            "url": _facade.RSS_URL_PREFIX + rel_audio,
            "duration": video_meta.get("duration", 0),
            "length": length,
            "audio_type": _audio_mime(),
            "chapters": chapters_tag,
            "link": _facade.bilibili_link_prefix + bv,
            "date": _timestamp_to_date(video_meta.get("pubdate", 0)),
        }
    )


def _scan_items(root: Root, kind: str, sid: str) -> list[str]:
    """Items for one season/series sid.

    A BV is published only when it is actually playable: its ``meta.json``
    must exist *and* its audio file must be on disk. A ``complete`` sentinel
    alone does not prove that — the sentinel can outlive the audio (the marker
    was written while the upload failed, or a pull restored the marker
    without its audio). Publishing such a BV would give every client a 404
    for that episode, so it is skipped instead.
    """
    items: list[str] = []
    # 一次性拉下整个频道目录的对象大小，避免逐个 stat() 打网络往返
    _warm(root, _rel(kind, sid))
    for video in _load_videos(root, kind, sid):
        bv = video["bvid"]
        try:
            video_meta = _load_video_meta(root, kind, sid, bv)
        except FileNotFoundError:
            logger.warning(f"===> {kind}: skipping {sid}/{bv} (meta.json missing)")
            continue
        if not _has_audio(root, kind, sid, bv):
            logger.warning(f"===> {kind}: skipping {sid}/{bv} (audio missing)")
            continue
        items.append(_render_item(root, kind, sid, bv, video_meta))
    return items


def _has_complete(root: Root, sid: str, bv: str) -> bool:
    """Whether the BV has a `complete` sentinel, meaning fetch succeeded."""
    return (_channel_dir(root, "new", sid) / bv / "complete").exists()


def _scan_new_items(root: Root, sids: list[str], top_n: int = 5) -> list[str]:
    """Merge the top-N newest videos across the given new-sids, return RSS item XML.

    For each sid, take the top_n by videos.json pubdate desc; then merge
    across all sids and re-sort by pubdate desc so the merged feed is also
    newest-first. BVs without a `complete` sentinel (fetch was interrupted /
    failed for that BV) are skipped silently — they have no local m4a so
    emitting an RSS item would point to a 404 on R2.

    A sid whose channel was never fetched locally is skipped as well: the
    `new` tree may legitimately be absent (e.g. a restore that only pulled
    the season feeds), and a missing directory must not abort the whole run.
    """
    candidates: list[tuple[int, dict, str]] = []  # (pubdate, video, sid)
    for sid in sids:
        # 先把该 sid 目录下的对象大小一次性拉进缓存，后续 stat() 不打网络
        _warm(root, _rel("new", sid))
        try:
            videos = _load_videos(root, "new", sid)
        except FileNotFoundError:
            logger.warning(f"===> new: skipping {sid} (videos.json missing)")
            continue
        sorted_videos = sorted(videos, key=lambda v: v.get("pubdate", 0), reverse=True)
        for v in sorted_videos[:top_n]:
            candidates.append((v.get("pubdate", 0), v, sid))

    candidates.sort(key=lambda c: c[0], reverse=True)

    items: list[str] = []
    for _pubdate, video, sid in candidates:
        bv = video["bvid"]
        if not _has_complete(root, sid, bv):
            logger.warning(
                f"===> new: skipping {sid}/{bv} (no complete marker, fetch failed)"
            )
            continue
        try:
            video_meta = _load_video_meta(root, "new", sid, bv)
        except FileNotFoundError:
            logger.warning(f"===> new: skipping {sid}/{bv} (meta.json missing)")
            continue
        if not _has_audio(root, "new", sid, bv):
            logger.warning(f"===> new: skipping {sid}/{bv} (audio missing)")
            continue
        summary = load_summary(_channel_dir(root, "new", sid) / bv)
        items.append(_render_item(root, "new", sid, bv, video_meta, summary))
    return items
