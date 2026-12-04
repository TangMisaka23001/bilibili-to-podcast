"""RSS XML generation for podcast clients.

Split by layer: :mod:`bilibili_podcast.rss._paths` resolves root-relative keys
and object handles, :mod:`bilibili_podcast.rss._data` loads JSON and the small
pure text helpers, :mod:`bilibili_podcast.rss._items` renders one ``<item>``
per playable BV, and :mod:`bilibili_podcast.rss._feeds` wraps scanned items
into a ``<channel>`` document.

Import order matters: submodules resolve ``from bilibili_podcast import rss as
_facade`` and read ``RSS_URL_PREFIX`` / ``AUDIO_FORMAT`` /
``bilibili_link_prefix`` off it at call time, so the re-exports below must be
in place before the first feed is built. That late binding is deliberate —
tests patch those three attributes here and expect the patches to reach the
renderers.

The five private helpers in ``__all__`` are re-exported because tests reach
them as ``rss.<name>``; the rest of the internals stay private to the package.
"""

from __future__ import annotations

from pathlib import Path

from bilibili_podcast.config import (
    AUDIO_FORMAT,
    RSS_URL_PREFIX,
    bilibili_link_prefix,
)
from bilibili_podcast.logger import get_logger
from bilibili_podcast.rss._data import (
    _channel_bilibili_link,
    _channel_sid_list_from,
    _load_json,
    _series_bilibili_link,
    _timestamp_to_date,
    _xml_escape,
)
from bilibili_podcast.rss._feeds import _channel_xml, _new_xml, _series_xml
from bilibili_podcast.rss._paths import Root, _write_text
from bilibili_podcast.store import S3Path, as_root

logger = get_logger()

__all__ = [
    "AUDIO_FORMAT",
    "RSS_URL_PREFIX",
    "Root",
    "_channel_bilibili_link",
    "_load_json",
    "_series_bilibili_link",
    "_timestamp_to_date",
    "_xml_escape",
    "bilibili_link_prefix",
    "generate",
]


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
