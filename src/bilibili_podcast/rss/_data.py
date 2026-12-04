"""JSON loading and the small pure text helpers every feed builder shares."""

from __future__ import annotations

import json
from email.utils import formatdate

from bilibili_podcast.rss._paths import Root, _channel_dir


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


def _channel_sid_list_from(config: dict, kind: str) -> list[str]:
    return [str(c["sid"]) for c in config.get(kind, [])]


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
