"""b2p-gen-index: generate output/index.html from config sources."""

from __future__ import annotations

import argparse
import asyncio
import json
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from bilibili_api.channel_series import ChannelSeries, ChannelSeriesType

from bilibili_podcast.config_loader import ConfigError, add_backend_argument, load_active_config
from bilibili_podcast.logger import get_logger
from bilibili_podcast.store import S3Path, StorePath, as_root, resolve_root

logger = get_logger()

#: 根路径句柄。本地是 ``pathlib.Path``，对象存储是 ``S3Path``。
Root = Path | StorePath

_IMAGE_PROXY = "https://images.weserv.nl/?url="


def _proxy_cover(url: str) -> str:
    """Rewrite B站 cover URLs through images.weserv.nl to bypass hotlink protection."""
    if not url:
        return url
    return _IMAGE_PROXY + url.replace("https://", "").replace("http://", "")


@dataclass(frozen=True)
class _Entry:
    kind: str
    sid: str
    title: str
    author: str
    cover: str
    link: str
    latest_title: str = ""
    latest_date: str = ""


def _fetch_meta(sid: str, uid: str, kind: str) -> dict:
    stype = ChannelSeriesType.SEASON if kind == "season" else ChannelSeriesType.SERIES
    cs = ChannelSeries(id_=int(sid), uid=int(uid), type_=stype)
    return asyncio.run(cs.get_meta())


def _load_latest(sid: str, kind: str, output_root: Root = Path("output")) -> tuple[str, str, str]:
    """Read the newest video's title + ISO date + cover URL from videos.json.

    Returns ("", "", "") when the file is missing (e.g. fetch hasn't run for this sid).
    """
    path = as_root(output_root) / f"bilibili-{kind}" / sid / "videos.json"
    if not path.is_file():
        return "", "", ""
    try:
        videos = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return "", "", ""
    if not videos:
        return "", "", ""
    newest = max(videos, key=lambda v: v.get("pubdate", 0))
    pubdate = newest.get("pubdate", 0)
    date_str = datetime.fromtimestamp(pubdate, tz=UTC).strftime("%Y-%m-%d") if pubdate else ""
    return newest.get("title", ""), date_str, newest.get("pic", "")


def _load_new_global_latest(output_root: Root = Path("output")) -> tuple[str, str, str]:
    """Across all bilibili-new/{sid}/videos.json, find the single newest video.

    Used by the rss/new.xml banner. Returns ("", "", "") if no new sid has
    any videos.json (or none has a positive pubdate).
    """
    best: tuple[int, dict] | None = None
    # 只扫 bilibili-new/{sid}/videos.json：``*`` 不跨目录分隔符，挂在
    # bilibili-new 下的 ``*/videos.json`` 恰好是一层 sid。作用域限定在
    # bilibili-new 是必要的——``bilibili-season/{sid}/videos.json`` 也是三层
    # 路径，放开就会把 season/series 的视频混进「最新视频合集」横幅；
    # 顺带把远端列举范围收窄到这个前缀。
    for path in (as_root(output_root) / "bilibili-new").glob("*/videos.json"):
        if not path.is_file():
            continue
        try:
            videos = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        for v in videos:
            pubdate = v.get("pubdate", 0)
            if best is None or pubdate > best[0]:
                best = (pubdate, v)
    if not best:
        return "", "", ""
    pubdate, newest = best
    date_str = datetime.fromtimestamp(pubdate, tz=UTC).strftime("%Y-%m-%d") if pubdate else ""
    return newest.get("title", ""), date_str, newest.get("pic", "")


#: Channel metas are one API call each and independent; a small pool keeps
#: index generation from serialising them.
_META_WORKERS = 4


def _entry_from_meta(
    kind: str, sid: str, uid: str, meta: dict, prefix: str, output_root: Root
) -> _Entry:
    if kind == "season":
        title = meta.get("title") or f"合集 {sid}"
        author = meta.get("upper", {}).get("name") or f"UP {uid}"
        cover = meta.get("cover", "")
    else:
        title = meta.get("name") or f"系列 {sid}"
        author = meta.get("upper", {}).get("name", "") or meta.get("name", "") or f"UP {uid}"
        cover = meta.get("cover", "")
    latest_title, latest_date, _ = _load_latest(sid, kind, output_root)
    return _Entry(
        kind=kind,
        sid=sid,
        title=title,
        author=author,
        cover=cover,
        link=f"{prefix}/rss/{kind}/{sid}.xml",
        latest_title=latest_title,
        latest_date=latest_date,
    )


_CSS = """\
  :root { --bg: #f2f2f7; --card-bg: #fff; --text: #1d1d1f; --sub: #86868b; --accent: #007aff; --btn-bg: #f2f2f7; --btn-hover: #e5e5ea; --tag-bg: #e8f0fe; --tag-text: #1a73e8; }
  @media (prefers-color-scheme: dark) { :root { --bg: #000; --card-bg: #1c1c1e; --text: #f5f5f7; --sub: #98989d; --accent: #0a84ff; --btn-bg: #2c2c2e; --btn-hover: #3a3a3c; --tag-bg: #1a3a5c; --tag-text: #7ab8ff; } }
  * { margin: 0; padding: 0; box-sizing: border-box; }
  body { font-family: -apple-system, BlinkMacSystemFont, "SF Pro Display", "Segoe UI", Roboto, sans-serif; background: var(--bg); color: var(--text); min-height: 100vh; }
  .container { max-width: 960px; margin: 0 auto; padding: 48px 20px 80px; }
  .page-header { text-align: center; margin-bottom: 40px; }
  .page-header h1 { font-size: 2em; font-weight: 700; letter-spacing: -0.5px; }
  .page-header p { color: var(--sub); margin-top: 6px; font-size: 0.95em; }
  .cards { display: grid; grid-template-columns: repeat(auto-fill, minmax(220px, 1fr)); gap: 20px; }
  .card { background: var(--card-bg); border-radius: 20px; overflow: hidden; display: flex; flex-direction: column; transition: transform 0.2s, box-shadow 0.2s; }
  .card:hover { transform: translateY(-4px); box-shadow: 0 12px 32px rgba(0,0,0,0.12); }
  .card-cover { aspect-ratio: 16 / 10; width: 100%; background: linear-gradient(135deg, #e0e0e0, #ccc); display: flex; align-items: center; justify-content: center; overflow: hidden; cursor: pointer; position: relative; }
  .card-cover img { width: 100%; height: 100%; object-fit: contain; padding: 4px; }
  .card-cover .placeholder { width: 52px; height: 52px; opacity: 0.3; }
  .card-body { padding: 14px 16px 12px; display: flex; flex-direction: column; min-width: 0; flex: 1; }
  .card-body h2 { font-size: 0.95em; font-weight: 600; line-height: 1.3; display: -webkit-box; -webkit-line-clamp: 2; -webkit-box-orient: vertical; overflow: hidden; margin-bottom: 4px; }
  .card-body .author { font-size: 0.82em; color: var(--sub); margin-bottom: 8px; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
  .card-body .bottom { display: flex; align-items: center; justify-content: space-between; margin-top: auto; }
  .card-body .tag { font-size: 0.72em; background: var(--tag-bg); color: var(--tag-text); padding: 2px 8px; border-radius: 8px; font-weight: 500; }
  .card-body .tag.season { background: #e8f0fe; color: #1a73e8; }
  .card-body .tag.series { background: #fce8e6; color: #ea4335; }
  @media (prefers-color-scheme: dark) { .card-body .tag.season { background: #1a3a5c; color: #7ab8ff; } .card-body .tag.series { background: #5c1a1a; color: #ff7a7a; } }
  .copy-btn { background: var(--btn-bg); border: none; color: var(--accent); font-size: 0.78em; font-weight: 500; padding: 6px 14px; border-radius: 20px; cursor: pointer; transition: background 0.15s; white-space: nowrap; }
  .copy-btn:hover { background: var(--btn-hover); }
  .copy-btn.copied { color: #34c759; }
  .card-body .latest { margin-top: 10px; padding-top: 10px; border-top: 1px solid rgba(0,0,0,0.06); font-size: 0.82em; color: var(--sub); }
  @media (prefers-color-scheme: dark) { .card-body .latest { border-top-color: rgba(255,255,255,0.08); } }
  .card-body .latest-label { font-weight: 500; color: var(--text); margin-bottom: 4px; }
  .card-body .latest-title { display: -webkit-box; -webkit-line-clamp: 2; -webkit-box-orient: vertical; overflow: hidden; line-height: 1.35; margin-bottom: 4px; color: var(--text); }
  .card-body .latest-date { font-size: 0.92em; opacity: 0.85; }
  .cards > .card.banner { grid-column: 1 / -1; background: linear-gradient(135deg, var(--tag-bg), var(--card-bg)); border: 1px solid rgba(0,0,0,0.04); display: flex; flex-direction: row; }
  @media (prefers-color-scheme: dark) { .cards > .card.banner { border-color: rgba(255,255,255,0.06); } }
  .card.banner > .card-cover { width: 280px; flex-shrink: 0; aspect-ratio: auto; height: 100%; }
  .card.banner .card-body.banner-body { flex: 1; padding: 18px 24px 16px; min-width: 0; }
  .card.banner .card-body h2 { font-size: 1.1em; -webkit-line-clamp: 1; margin-bottom: 4px; }
  .card.banner .author { font-size: 0.85em; }
  @media (max-width: 520px) { .card.banner { flex-direction: column; } .card.banner > .card-cover { width: 100%; height: auto; aspect-ratio: 16 / 10; } }
  .card-body .tag.new { background: #34c759; color: #fff; }
  @media (prefers-color-scheme: dark) { .card-body .tag.new { background: #30d158; color: #000; } }
  .toast { position: fixed; bottom: 32px; left: 50%; transform: translateX(-50%); background: var(--text); color: var(--bg); padding: 10px 24px; border-radius: 20px; font-size: 0.88em; opacity: 0; transition: opacity 0.3s; pointer-events: none; z-index: 100; }
  .toast.show { opacity: 1; }
  @media (max-width: 520px) { .cards { grid-template-columns: repeat(2, 1fr); gap: 12px; } .card-body { padding: 10px 12px; } }
"""


_JS = r"""function copyRSS(url, btn) {
  navigator.clipboard.writeText(url).then(() => {
    btn.textContent = '\u2714 已复制';
    btn.classList.add('copied');
    setTimeout(() => { btn.textContent = '复制链接'; btn.classList.remove('copied'); }, 2000);
  });
}"""


def _banner_html(prefix: str, new_refs: list[dict], latest_pic: str = "") -> str:
    """Top-of-page banner linking to rss/new.xml, only emitted when new_refs non-empty.

    When `latest_pic` is provided (from the cross-sid newest video in
    bilibili-new/), it is shown as the cover; otherwise the banner renders
    without a cover image (existing behavior).
    """
    link = f"{prefix}/rss/new.xml"
    cover_html = (
        f'<div class="card-cover" onclick="window.open(\'{link}\')">'
        f'<img src="{_proxy_cover(latest_pic)}" alt="" loading="lazy" referrerpolicy="no-referrer">'
        f"</div>"
        if latest_pic
        else ""
    )
    return f"""<div class="card banner">
{cover_html}<div class="card-body banner-body">
<h2>最新视频合集</h2>
<div class="author">B 站新发现合集 / 系列实时更新（每个链接取最近 5 个视频，跨 sid 合并）</div>
<div class="bottom">
<span class="tag new">新</span>
<button class="copy-btn" onclick="copyRSS('{link}',this)">复制链接</button>
</div>
</div>
</div>"""


def _card_html(entry: _Entry) -> str:
    """Render one entry as a card; the banner card is ``_banner_html``'s job.

    Kept out of ``_html`` so the per-entry markup and the page skeleton can be
    read and changed independently.
    """
    return f"""<div class="card">
<div class="card-cover" onclick="window.open('{entry.link}')">{
        '<img src="'
        + _proxy_cover(entry.cover)
        + '" alt="" loading="lazy" referrerpolicy="no-referrer">'
        if entry.cover
        else '<svg class="placeholder" viewBox="0 0 24 24" fill="currentColor"><path d="M12 2C6.48 2 2 6.48 2 12s4.48 10 10 10 10-4.48 10-10S17.52 2 12 2zm-1 15v-6l5 3-5 3z"/></svg>'
    }</div>
<div class="card-body">
<h2>{entry.title}</h2>
<div class="author">{entry.author}</div>
<div class="bottom">
<span class="tag {"season" if entry.kind == "season" else "series"}">{
        "合集" if entry.kind == "season" else "系列"
    }</span>
<button class="copy-btn" onclick="copyRSS('{entry.link}',this)">复制链接</button>
</div>
{
        (
            '<div class="latest">'
            + '<div class="latest-label">最新一集</div>'
            + f'<div class="latest-title">{entry.latest_title}</div>'
            + f'<div class="latest-date">{entry.latest_date}</div>'
            + "</div>"
        )
        if entry.latest_title
        else ""
    }
</div>
</div>"""


def _html(entry_list: list[_Entry], banner_html: str = "") -> str:
    cards = (
        banner_html
        + ("\n" if banner_html and entry_list else "")
        + "\n".join(_card_html(entry) for entry in entry_list)
    )

    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>bilibili podcast</title>
<style>
{_CSS}
</style>
</head>
<body>
<div class="container">
<header class="page-header">
<h1>bilibili podcast</h1>
<p>B 站视频合集 / 播客订阅</p>
</header>
<div class="cards">
{cards}
</div>
</div>
<script>
{_JS}
</script>
</body>
</html>
"""


def _build_entries(
    specs: list[tuple[str, str, str]], prefix: str, output_root: Root
) -> list[_Entry]:
    """Fetch channel metas concurrently, keeping config order."""
    if not specs:
        return []
    with ThreadPoolExecutor(max_workers=_META_WORKERS) as pool:
        metas = list(pool.map(lambda spec: _fetch_meta(spec[1], spec[2], spec[0]), specs))
    return [
        _entry_from_meta(kind, sid, uid, meta, prefix, output_root)
        for (kind, sid, uid), meta in zip(specs, metas, strict=True)
    ]


def generate(
    config_path: str,
    output: str | Path | S3Path,
    output_root: str | Path | S3Path = "output",
) -> None:
    """生成 index.html。

    ``output_root`` 与 ``output`` 都支持本地路径和对象存储句柄：产物 key
    恒等于相对 ``output_root`` 的路径。
    """
    config = load_active_config(config_path)
    prefix = config["RSS_URL_PREFIX"].rstrip("/")
    root = as_root(output_root)

    specs = [
        (kind, str(c["sid"]), str(c["uid"]))
        for kind in ("season", "series")
        for c in config.get(kind, [])
    ]
    entries = _build_entries(specs, prefix, root)

    banner = (
        _banner_html(
            prefix,
            config.get("new", []),
            latest_pic=_load_new_global_latest(root)[2],
        )
        if config.get("new")
        else ""
    )
    out_path = as_root(output)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(_html(entries, banner_html=banner), encoding="utf-8")
    logger.info(f"===> wrote {output} ({len(entries)} entries, banner={'yes' if banner else 'no'})")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Generate the bucket's index.html from config")
    parser.add_argument("--config", default="config.yaml")
    parser.add_argument(
        "--output-root",
        default="output",
        help="Root for reading bilibili-{season|series}/{sid}/videos.json "
        "and the default home of the generated index.html",
    )
    parser.add_argument(
        "--output", default=None, help="HTML output path (default: <output-root>/index.html)"
    )
    add_backend_argument(parser)
    args = parser.parse_args(argv)
    try:
        config = load_active_config(args.config)
    except ConfigError as e:
        print(f"error: {e}")
        return 1
    root = resolve_root(config, args.output_root, args.backend)
    output = args.output or (root / "index.html")
    generate(args.config, output, output_root=root)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
