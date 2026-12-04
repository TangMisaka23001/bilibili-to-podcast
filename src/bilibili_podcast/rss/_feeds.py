"""Feed-level assembly: wrap scanned items into one ``<channel>`` document.

Three shapes exist — one season feed, one series feed, and the merged
``rss/new.xml`` that borrows its channel metadata from whichever collection
was actually fetched locally.
"""

from __future__ import annotations

from string import Template

from bilibili_podcast import rss as _facade
from bilibili_podcast.rss._data import (
    _channel_bilibili_link,
    _load_dict,
    _series_bilibili_link,
    _xml_escape,
)
from bilibili_podcast.rss._items import _scan_items, _scan_new_items
from bilibili_podcast.rss._paths import Root, _channel_dir
from bilibili_podcast.xml_template import channel_template, feed_xml_template


def _channel_xml(root: Root, channel: str) -> str:
    meta = _load_dict(_channel_dir(root, "season", channel) / "meta.json")
    channel_string = Template(channel_template).substitute(
        {
            "atom_link": f"{_facade.RSS_URL_PREFIX}rss/{channel}.xml",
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
            "atom_link": f"{_facade.RSS_URL_PREFIX}rss/{series}.xml",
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
            "atom_link": f"{_facade.RSS_URL_PREFIX}rss/new.xml",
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
