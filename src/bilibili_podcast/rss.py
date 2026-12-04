"""RSS XML generation for podcast clients.

Every path derives from one ``output_root``: a file's bucket key is exactly its
path relative to that root, so the public URL is ``RSS_URL_PREFIX + <rel path>``.
Keeping that invariant in one place is why this module has no path constants.
"""
from __future__ import annotations

import json
from email.utils import formatdate
from pathlib import Path
from string import Template

from bilibili_podcast.bilibili.summary import (
    CHAPTERS_FILE,
    Summary,
    format_timestamp,
    load_summary,
    public_chapters,
)
from bilibili_podcast.config import (
    AUDIO_FORMAT,
    RSS_URL_PREFIX,
    bilibili_link_prefix,
)
from bilibili_podcast.logger import get_logger
from bilibili_podcast.store import S3Path, StorePath, as_root
from bilibili_podcast.xml_template import (
    channel_template,
    feed_xml_template,
    item_template,
)

logger = get_logger()

#: 根路径句柄。本地是 ``pathlib.Path``，对象存储是 ``S3Path``——两者支持
#: 同一套操作，所以本模块的代码在两种后端上完全一致。
Root = Path | StorePath

#: Directory name per feed kind. The same string is the R2 key prefix.
_KIND_DIR = {
    "season": "bilibili-season",
    "series": "bilibili-series",
    "new": "bilibili-new",
}

#: Container -> MIME type for ``<enclosure type>``. A wrong value makes some
#: clients hand the file to the wrong demuxer, so it must follow AUDIO_FORMAT.
_AUDIO_MIME = {
    "m4a": "audio/mp4",
    "mp3": "audio/mpeg",
    "opus": "audio/ogg",
    "flac": "audio/flac",
}


def _audio_mime() -> str:
    return _AUDIO_MIME.get(AUDIO_FORMAT.lower(), "application/octet-stream")


def _channel_sid_list_from(config: dict, kind: str) -> list[str]:
    return [str(c["sid"]) for c in config.get(kind, [])]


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


def _load_json(path: Root) -> dict | list:
    return json.loads(path.read_text(encoding="utf-8"))


def _load_dict(path: Root) -> dict:
    """Read a JSON object; a wrong shape is a loud error, not a silent skip."""
    data = _load_json(path)
    if not isinstance(data, dict):
        raise ValueError(f"expected a JSON object: {path}")
    return data


def _load_list(path: Root) -> list[dict]:
    """Read a JSON array of objects; a wrong shape is a loud error."""
    data = _load_json(path)
    if not isinstance(data, list):
        raise ValueError(f"expected a JSON array: {path}")
    return data


def _load_videos(root: Root, kind: str, sid: str) -> list[dict]:
    return _load_list(_channel_dir(root, kind, sid) / "videos.json")


def _load_video_meta(root: Root, kind: str, sid: str, bv: str) -> dict:
    return _load_dict(_channel_dir(root, kind, sid) / bv / "meta.json")


def _audio_path(root: Root, kind: str, sid: str, bv: str) -> Root:
    """Path of a BV's audio — the file an enclosure points at."""
    return root / _rel(kind, sid, bv, f"{bv}.{AUDIO_FORMAT}")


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


def _channel_bilibili_link(uid: str, sid: str) -> str:
    return f"https://space.bilibili.com/{uid}/lists/{sid}?type=season"


def _series_bilibili_link(uid: str, sid: str) -> str:
    return f"https://space.bilibili.com/{uid}/lists/{sid}?type=series"


def _timestamp_to_date(timestamp: float) -> str:
    return formatdate(timestamp, localtime=False, usegmt=True)


def _xml_escape(text: str) -> str:
    return (
        text.replace("&", "&amp;")
            .replace("<", "&lt;")
            .replace(">", "&gt;")
            .replace('"', "&quot;")
            .replace("'", "&apos;")
    )


#: description 里给章节明细的字数预算，超出后只保留章节标题。
_DESCRIPTION_BUDGET = 1200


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

    parts.append(f"原视频：{bilibili_link_prefix}{bv}")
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
    rel_audio = _rel(kind, sid, bv, f"{bv}.{AUDIO_FORMAT}")
    local_audio = _audio_path(root, kind, sid, bv)
    length = local_audio.stat().st_size if local_audio.exists() else 0

    description = video_meta.get("desc", "")
    chapters_tag = ""
    if summary is not None and summary.available:
        description = _description_with_summary(bv, summary)
        if public_chapters(summary):
            rel_chapters = _rel(kind, sid, bv, CHAPTERS_FILE)
            chapters_tag = (
                f'\n<podcast:chapters url="{RSS_URL_PREFIX}{rel_chapters}"'
                f' type="application/json+chapters"/>'
            )

    return Template(item_template).substitute(
        {
            "title": _xml_escape(video_meta.get("title", bv)),
            "description": _xml_escape(description),
            "image": _xml_escape(video_meta.get("pic", "")),
            "url": RSS_URL_PREFIX + rel_audio,
            "duration": video_meta.get("duration", 0),
            "length": length,
            "audio_type": _audio_mime(),
            "chapters": chapters_tag,
            "link": bilibili_link_prefix + bv,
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


def _channel_xml(root: Root, channel: str) -> str:
    meta = _load_dict(_channel_dir(root, "season", channel) / "meta.json")
    channel_string = Template(channel_template).substitute(
        {
            "atom_link": f"{RSS_URL_PREFIX}rss/{channel}.xml",
            "author": meta["upper"]["name"],
            "title": _xml_escape(meta["title"]),
            "description": _xml_escape(meta["title"]),
            "link": _channel_bilibili_link(meta["mid"], meta["id"]),
            "category": "",
            "image": _xml_escape(meta["cover"]),
            "items": "\n".join(_scan_items(root, "season", channel)),
        }
    )
    return Template(feed_xml_template).substitute({"channel": channel_string})


def _series_xml(root: Root, series: str) -> str:
    meta = _load_dict(_channel_dir(root, "series", series) / "meta.json")
    series_string = Template(channel_template).substitute(
        {
            "atom_link": f"{RSS_URL_PREFIX}rss/{series}.xml",
            "author": meta["name"],
            "title": _xml_escape(meta["name"]),
            "description": meta["description"],
            "link": _series_bilibili_link(meta["mid"], meta["series_id"]),
            "category": "",
            "image": "",
            "items": "\n".join(_scan_items(root, "series", series)),
        }
    )
    return Template(feed_xml_template).substitute({"channel": series_string})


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


def _new_channel_fields(
    root: Root, sids: list[str], uids: list[str], kinds: list[str]
) -> dict[str, str]:
    """Channel-level fields for rss/new.xml, taken from the first sid with a meta.json.

    The merged feed has no channel of its own, so its author / cover / link are
    borrowed from whichever collection actually has local metadata. When none
    does the feed still renders — just without those fields.
    """
    first_index = next(
        (
            index
            for index, sid in enumerate(sids)
            if (_channel_dir(root, "new", sid) / "meta.json").is_file()
        ),
        None,
    )
    if first_index is None:
        return {"author": "", "link": "", "image": ""}

    first_sid = sids[first_index]
    first_meta = _load_dict(_channel_dir(root, "new", first_sid) / "meta.json")
    upper = first_meta.get("upper", {})
    link = (
        _channel_bilibili_link(uids[first_index], first_sid)
        if kinds[first_index] == "season"
        else _series_bilibili_link(uids[first_index], first_sid)
    )
    return {
        "author": upper.get("name") or "Unknown",
        "link": link,
        "image": first_meta.get("cover") or upper.get("face", ""),
    }


def _new_xml(root: Root, sids: list[str], uids: list[str], kinds: list[str], top_n: int = 5) -> str:
    """Build the merged rss/new.xml.

    Channel-level fields (author / image / link) are taken from the first
    sid that has a local meta.json; items are merged across all sids. When no
    sid was fetched locally the feed still renders, just without channel
    metadata.
    """
    items = _scan_new_items(root, sids, top_n=top_n)
    fields = _new_channel_fields(root, sids, uids, kinds)
    title = "最新视频合集"

    channel_string = Template(channel_template).substitute(
        {
            "atom_link": f"{RSS_URL_PREFIX}rss/new.xml",
            "author": _xml_escape(fields["author"]),
            "title": _xml_escape(title),
            "description": _xml_escape(title),
            "link": fields["link"],
            "category": "",
            "image": _xml_escape(fields["image"]),
            "items": "\n".join(items),
        }
    )
    return Template(feed_xml_template).substitute({"channel": channel_string})


def generate(
    config: dict,
    output_root: str | Path | S3Path = "output",
    top_n: int = 5,
) -> None:
    """生成 RSS 产物。

    ``output_root`` 既可以是本地目录（``str`` / ``Path``），也可以是对象存储
    的根句柄（``S3Path``）——产物 key 恒等于相对该根的路径。
    """
    root = as_root(output_root)
    rss_dir = root / "rss"
    rss_dir.mkdir(parents=True, exist_ok=True)

    for channel in _channel_sid_list_from(config, "season"):
        out_path = rss_dir / "season" / f"{channel}.xml"
        try:
            body = _channel_xml(root, channel)
        except FileNotFoundError:
            # 合集从未抓取过（或已被 prune），没有 meta.json 就没法渲染，
            # 跳过这一个合集，不该让整轮 RSS 失败。
            logger.warning(f"===> season: skipping {channel} (meta.json missing)")
            continue
        _write_text(out_path, body)
        logger.info(f"===> wrote {out_path}")

    for series in _channel_sid_list_from(config, "series"):
        out_path = rss_dir / "series" / f"{series}.xml"
        try:
            body = _series_xml(root, series)
        except FileNotFoundError:
            logger.warning(f"===> series: skipping {series} (meta.json missing)")
            continue
        _write_text(out_path, body)
        logger.info(f"===> wrote {out_path}")

    new_refs = config.get("new", [])
    if new_refs:
        sids = [str(c["sid"]) for c in new_refs]
        uids = [str(c["uid"]) for c in new_refs]
        kinds = [c["type"] for c in new_refs]
        out_path = rss_dir / "new.xml"
        _write_text(out_path, _new_xml(root, sids, uids, kinds, top_n=top_n))
        logger.info(f"===> wrote {out_path}")
