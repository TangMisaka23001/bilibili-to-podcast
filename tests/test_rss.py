"""Tests for bilibili_podcast.rss — RSS XML generation."""

from __future__ import annotations

import json
from pathlib import Path

import bilibili_podcast.rss as rss


def _write_json(path: Path, data: dict | list) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False))


def _write_audio(video_dir: Path, bv: str) -> None:
    """Create the audio file an enclosure points at.

    The RSS generator only publishes a BV whose audio is really on disk, so
    every fixture that expects an item needs one.
    """
    video_dir.mkdir(parents=True, exist_ok=True)
    (video_dir / f"{bv}.m4a").write_bytes(b"fake-m4a-data" * 100)


def _setup_season_channel(base: str, sid: str, videos: list[dict]) -> None:
    ch = Path(base) / sid
    _write_json(
        ch / "meta.json",
        {
            "id": int(sid),
            "mid": 391930545,
            "title": f"合集 {sid}",
            "cover": f"https://i.example.com/{sid}.jpg",
            "upper": {"name": f"UP{sid}"},
        },
    )
    _write_json(ch / "videos.json", videos)
    for v in videos:
        bv = v["bvid"]
        _write_json(
            ch / bv / "meta.json",
            {
                "bvid": bv,
                "title": v["title"],
                "desc": v.get("desc", ""),
                "pic": v.get("pic", ""),
                "duration": v.get("duration", 0),
                "pubdate": v.get("pubdate", 0),
            },
        )
        _write_audio(ch / bv, bv)
        (ch / bv / "complete").touch()


def _setup_series_channel(base: str, sid: str, videos: list[dict]) -> None:
    ch = Path(base) / sid
    _write_json(
        ch / "meta.json",
        {
            "series_id": int(sid),
            "mid": 12345,
            "name": f"系列 {sid}",
            "description": f"描述 {sid}",
            "cover": "",
        },
    )
    _write_json(ch / "videos.json", videos)
    for v in videos:
        bv = v["bvid"]
        _write_json(
            ch / bv / "meta.json",
            {
                "bvid": bv,
                "title": v["title"],
                "desc": v.get("desc", ""),
                "pic": v.get("pic", ""),
                "duration": v.get("duration", 0),
                "pubdate": v.get("pubdate", 0),
            },
        )
        _write_audio(ch / bv, bv)
        (ch / bv / "complete").touch()


# --- pure helpers ---


def test_channel_sid_list_from_returns_sids():
    assert rss._channel_sid_list_from({"season": [{"sid": 10}, {"sid": 20}]}, "season") == [
        "10",
        "20",
    ]


def test_channel_sid_list_from_missing_key_returns_empty():
    assert rss._channel_sid_list_from({}, "season") == []


def test_channel_bilibili_link():
    assert (
        rss._channel_bilibili_link("1", "10") == "https://space.bilibili.com/1/lists/10?type=season"
    )


def test_series_bilibili_link():
    assert (
        rss._series_bilibili_link("2", "20") == "https://space.bilibili.com/2/lists/20?type=series"
    )


def test_timestamp_to_date():
    result = rss._timestamp_to_date(1700000000)
    assert "2023" in result
    assert "GMT" in result


def test_xml_escape_handles_all_five_entities():
    assert rss._xml_escape("a & b < c > d \" e ' f") == "a &amp; b &lt; c &gt; d &quot; e &apos; f"


# --- generate season ---


def test_generate_season_creates_rss_xml(monkeypatch, tmp_path: Path):
    base = tmp_path / "bilibili-season"
    _setup_season_channel(
        str(base),
        "598034",
        [
            {
                "bvid": "BV1aa",
                "title": "第一集",
                "desc": "简介 <>&",
                "pic": "https://i.example.com/1.jpg",
                "duration": 123,
                "pubdate": 1700000000,
            },
            {
                "bvid": "BV1bb",
                "title": "第二集",
                "desc": "简介2",
                "pic": "https://i.example.com/2.jpg",
                "duration": 456,
                "pubdate": 1700001000,
            },
        ],
    )

    monkeypatch.setattr(rss, "RSS_URL_PREFIX", "https://podcast.example.com/")
    monkeypatch.setattr(rss, "AUDIO_FORMAT", "m4a")
    monkeypatch.setattr(rss, "bilibili_link_prefix", "https://www.bilibili.com/video/")

    rss.generate({"season": [{"uid": "1", "sid": "598034"}]}, str(tmp_path))

    xml = (tmp_path / "rss" / "season" / "598034.xml").read_text()
    assert xml.startswith('<?xml version="1.0" encoding="UTF-8"?>')
    assert '<rss version="2.0"' in xml
    assert 'xmlns:itunes="http://www.itunes.com/dtds/podcast-1.0.dtd"' in xml
    assert "<title>合集 598034</title>" in xml
    assert "<itunes:author>UP598034</itunes:author>" in xml
    assert '<itunes:image href="https://i.example.com/598034.jpg" />' in xml
    assert "<title>第一集</title>" in xml
    assert "<title>第二集</title>" in xml
    assert (
        'enclosure url="https://podcast.example.com/bilibili-season/598034/BV1aa/BV1aa.m4a"' in xml
    )
    # enclosure type must match AUDIO_FORMAT (m4a -> audio/mp4), not audio/mpeg
    assert 'type="audio/mp4"' in xml
    assert "<itunes:duration>123</itunes:duration>" in xml
    # & -> &amp;, < > stay literal in XML text
    assert "<description>简介 &lt;&gt;&amp;</description>" in xml


# --- generate season/series: missing video_meta fields -> empty strings ---


def test_generate_season_tolerates_missing_video_meta_fields(monkeypatch, tmp_path: Path):
    """If a video's meta.json is missing desc/pic/duration/pubdate/title, RSS still renders with empty values."""
    base = tmp_path / "bilibili-season"
    ch = base / "598034"
    _write_json(
        ch / "meta.json",
        {
            "id": 598034,
            "mid": 1,
            "title": "合集 598034",
            "cover": "x.jpg",
            "upper": {"name": "UP1"},
        },
    )
    _write_json(ch / "videos.json", [{"bvid": "BV1thin"}])
    # meta.json only has bvid — every other field missing
    _write_json(ch / "BV1thin" / "meta.json", {"bvid": "BV1thin"})
    _write_audio(ch / "BV1thin", "BV1thin")
    (ch / "BV1thin" / "complete").touch()

    monkeypatch.setattr(rss, "RSS_URL_PREFIX", "https://podcast.example.com/")
    monkeypatch.setattr(rss, "AUDIO_FORMAT", "m4a")
    monkeypatch.setattr(rss, "bilibili_link_prefix", "https://www.bilibili.com/video/")

    rss.generate({"season": [{"uid": "1", "sid": "598034"}]}, str(tmp_path))

    xml = (tmp_path / "rss" / "season" / "598034.xml").read_text()
    # Should render without raising, with empty values for missing fields
    assert "<title>BV1thin</title>" in xml
    assert "<description></description>" in xml
    assert '<itunes:image href="" />' in xml
    assert "<itunes:duration>0</itunes:duration>" in xml


# --- generate series ---


def test_generate_series_tolerates_missing_video_meta_fields(monkeypatch, tmp_path: Path):
    """If a series video's meta.json is missing desc/pic/duration/pubdate/title, RSS still renders."""
    base = tmp_path / "bilibili-series"
    sid = "4891774"
    ch = base / sid
    _write_json(
        ch / "meta.json",
        {
            "series_id": int(sid),
            "mid": 12345,
            "name": f"系列 {sid}",
            "description": "d",
            "cover": "",
        },
    )
    _write_json(ch / "videos.json", [{"bvid": "BV2thin"}])
    # meta.json only has bvid
    _write_json(ch / "BV2thin" / "meta.json", {"bvid": "BV2thin"})
    _write_audio(ch / "BV2thin", "BV2thin")

    monkeypatch.setattr(rss, "RSS_URL_PREFIX", "https://podcast.example.com/")
    monkeypatch.setattr(rss, "AUDIO_FORMAT", "m4a")

    rss.generate({"series": [{"uid": "2", "sid": sid}]}, str(tmp_path))

    xml = (tmp_path / "rss" / "series" / f"{sid}.xml").read_text()
    assert "<title>BV2thin</title>" in xml
    assert "<description></description>" in xml
    assert "<itunes:duration>0</itunes:duration>" in xml


def test_generate_series_creates_rss_xml(monkeypatch, tmp_path: Path):
    base = tmp_path / "bilibili-series"
    sid = "4891774"
    _setup_series_channel(
        str(base),
        sid,
        [
            {
                "bvid": "BV2cc",
                "title": "剧集一",
                "desc": "desc",
                "pic": "https://i.example.com/3.jpg",
                "duration": 789,
                "pubdate": 1700002000,
            },
        ],
    )

    monkeypatch.setattr(rss, "RSS_URL_PREFIX", "https://podcast.example.com/")
    monkeypatch.setattr(rss, "AUDIO_FORMAT", "m4a")

    config = {"series": [{"uid": "2", "sid": sid}]}
    rss.generate(config, str(tmp_path))

    xml = (tmp_path / "rss" / "series" / f"{sid}.xml").read_text()
    assert "<title>系列 4891774</title>" in xml
    assert "<itunes:author>系列 4891774</itunes:author>"
    assert "<title>剧集一</title>" in xml
    assert (
        'enclosure url="https://podcast.example.com/bilibili-series/4891774/BV2cc/BV2cc.m4a"' in xml
    )
    assert "<itunes:duration>789</itunes:duration>"


# --- edge cases ---


def test_generate_empty_config_creates_rss_dir(monkeypatch, tmp_path: Path):
    monkeypatch.setattr(rss, "RSS_URL_PREFIX", "https://x/")
    rss.generate({"season": [], "series": []}, str(tmp_path))
    assert (tmp_path / "rss").is_dir()


def test_generate_both_season_and_series(monkeypatch, tmp_path: Path):
    sbase = tmp_path / "bilibili-season"
    _setup_season_channel(
        str(sbase),
        "10",
        [
            {"bvid": "BV3dd", "title": "S1", "desc": "", "pic": "", "duration": 1, "pubdate": 1},
        ],
    )
    xbase = tmp_path / "bilibili-series"
    _setup_series_channel(
        str(xbase),
        "20",
        [
            {"bvid": "BV4ee", "title": "X1", "desc": "", "pic": "", "duration": 2, "pubdate": 2},
        ],
    )

    monkeypatch.setattr(rss, "RSS_URL_PREFIX", "https://p.example.com/")
    monkeypatch.setattr(rss, "AUDIO_FORMAT", "m4a")

    rss.generate(
        {
            "season": [{"uid": "1", "sid": "10"}],
            "series": [{"uid": "2", "sid": "20"}],
        },
        str(tmp_path),
    )

    assert (tmp_path / "rss" / "season" / "10.xml").exists()
    assert (tmp_path / "rss" / "series" / "20.xml").exists()


# --- _load_json ---


def test_load_json_reads_file(tmp_path: Path):
    p = tmp_path / "test.json"
    p.write_text('{"key": "value"}')
    assert rss._load_json(p) == {"key": "value"}


# --- generate new (merged feed) ---


def _setup_new_channel(base: str, sid: str, videos: list[dict], kind: str = "season") -> None:
    ch = Path(base) / sid
    if kind == "season":
        _write_json(
            ch / "meta.json",
            {
                "id": int(sid),
                "mid": 391930545,
                "title": f"合集 {sid}",
                "cover": f"https://i.example.com/new-{sid}.jpg",
                "upper": {"name": f"UPnew{sid}"},
            },
        )
    else:
        _write_json(
            ch / "meta.json",
            {
                "series_id": int(sid),
                "mid": 12345,
                "name": f"系列 {sid}",
                "description": f"描述 {sid}",
                "cover": f"https://i.example.com/new-{sid}.jpg",
                "upper": {"name": f"UPnew{sid}"},
            },
        )
    _write_json(ch / "videos.json", videos)
    for v in videos:
        bv = v["bvid"]
        _write_json(
            ch / bv / "meta.json",
            {
                "bvid": bv,
                "title": v["title"],
                "desc": v.get("desc", ""),
                "pic": v.get("pic", ""),
                "duration": v.get("duration", 0),
                "pubdate": v.get("pubdate", 0),
            },
        )
        _write_audio(ch / bv, bv)
        (ch / bv / "complete").touch()


def test_generate_new_merges_top_n_across_sids(monkeypatch, tmp_path: Path):
    """new.xml merges the top-5 newest per sid across multiple new-sids."""
    base = tmp_path / "bilibili-new"
    _setup_new_channel(
        str(base),
        "100",
        [
            {"bvid": "BVaa1", "title": "A1", "pubdate": 1700000100, "duration": 10, "pic": ""},
            {"bvid": "BVaa2", "title": "A2", "pubdate": 1700000200, "duration": 20, "pic": ""},
            {"bvid": "BVaa3", "title": "A3", "pubdate": 1700000300, "duration": 30, "pic": ""},
        ],
    )
    _setup_new_channel(
        str(base),
        "200",
        [
            {"bvid": "BVbb1", "title": "B1", "pubdate": 1700000150, "duration": 11, "pic": ""},
            {"bvid": "BVbb2", "title": "B2", "pubdate": 1700000250, "duration": 21, "pic": ""},
        ],
    )

    monkeypatch.setattr(rss, "RSS_URL_PREFIX", "https://p.example.com/")
    monkeypatch.setattr(rss, "AUDIO_FORMAT", "m4a")
    monkeypatch.setattr(rss, "bilibili_link_prefix", "https://www.bilibili.com/video/")

    config = {
        "season": [],
        "series": [],
        "new": [
            {"uid": "1", "sid": "100", "type": "season"},
            {"uid": "2", "sid": "200", "type": "season"},
        ],
    }
    rss.generate(config, str(tmp_path))

    out = tmp_path / "rss" / "new.xml"
    assert out.exists()
    xml = out.read_text()

    # Title is the user-requested "最新视频合集"
    assert "<title>最新视频合集</title>" in xml
    # All 5 items present (2 + 3 = 5)
    for title in ("A1", "A2", "A3", "B1", "B2"):
        assert f"<title>{title}</title>" in xml
    # Channel-level fields come from the first sid (100)
    assert "<itunes:author>UPnew100</itunes:author>" in xml
    assert 'enclosure url="https://p.example.com/bilibili-new/100/BVaa3/BVaa3.m4a"' in xml
    # Newest-first across sids: BVaa3 (pubdate 1700000300) before BVbb2 (1700000250)
    assert xml.find("BVaa3") < xml.find("BVbb2")


def test_generate_new_caps_each_sid_at_top_n(monkeypatch, tmp_path: Path):
    """Each sid contributes at most top_n items even if it has more videos."""
    base = tmp_path / "bilibili-new"
    videos = [
        {"bvid": f"BV{i}", "title": f"t{i}", "pubdate": 1700000000 + i, "duration": i, "pic": ""}
        for i in range(10)
    ]
    _setup_new_channel(str(base), "100", videos)

    monkeypatch.setattr(rss, "RSS_URL_PREFIX", "https://p.example.com/")
    monkeypatch.setattr(rss, "AUDIO_FORMAT", "m4a")
    monkeypatch.setattr(rss, "bilibili_link_prefix", "https://www.bilibili.com/video/")

    config = {"season": [], "series": [], "new": [{"uid": "1", "sid": "100", "type": "season"}]}
    rss.generate(config, str(tmp_path), top_n=5)

    xml = (tmp_path / "rss" / "new.xml").read_text()
    # Top 5 by pubdate: i=9,8,7,6,5 → BV9,BV8,BV7,BV6,BV5
    for i in (5, 6, 7, 8, 9):
        assert f"<title>t{i}</title>" in xml
    # Excluded: i=0..4
    for i in (0, 1, 2, 3, 4):
        assert f"<title>t{i}</title>" not in xml


def test_generate_new_skipped_when_array_empty(monkeypatch, tmp_path: Path):
    monkeypatch.setattr(rss, "RSS_URL_PREFIX", "https://p.example.com/")
    config = {"season": [], "series": [], "new": []}
    rss.generate(config, str(tmp_path))
    assert not (tmp_path / "rss" / "new.xml").exists()


def test_generate_new_handles_series_kind(monkeypatch, tmp_path: Path):
    """new array supports series kind; link uses the series bilibili URL."""
    base = tmp_path / "bilibili-new"
    _setup_new_channel(
        str(base),
        "999",
        [
            {"bvid": "BVx", "title": "X", "pubdate": 1700000500, "duration": 1, "pic": ""},
        ],
        kind="series",
    )

    monkeypatch.setattr(rss, "RSS_URL_PREFIX", "https://p.example.com/")
    monkeypatch.setattr(rss, "AUDIO_FORMAT", "m4a")
    monkeypatch.setattr(rss, "bilibili_link_prefix", "https://www.bilibili.com/video/")

    config = {"season": [], "series": [], "new": [{"uid": "2", "sid": "999", "type": "series"}]}
    rss.generate(config, str(tmp_path))

    xml = (tmp_path / "rss" / "new.xml").read_text()
    assert "<title>最新视频合集</title>" in xml
    assert "<title>X</title>" in xml
    assert "<link>https://space.bilibili.com/2/lists/999?type=series</link>" in xml


def test_generate_new_skips_bv_without_complete_marker(monkeypatch, tmp_path: Path):
    """If a BV appears in videos.json (top-5) but has no `complete` sentinel
    (fetch was interrupted), the RSS generator must skip it silently instead
    of crashing on the missing meta.json."""
    base = tmp_path / "bilibili-new"
    _setup_new_channel(
        str(base),
        "100",
        [
            {"bvid": "BVok", "title": "OK", "pubdate": 1700000200, "duration": 1, "pic": ""},
            {
                "bvid": "BVbroken",
                "title": "BROKEN",
                "pubdate": 1700000300,
                "duration": 1,
                "pic": "",
            },
        ],
    )
    # Remove the complete sentinel for the broken BV to simulate fetch failure
    (base / "100" / "BVbroken" / "complete").unlink()

    monkeypatch.setattr(rss, "RSS_URL_PREFIX", "https://p.example.com/")
    monkeypatch.setattr(rss, "AUDIO_FORMAT", "m4a")
    monkeypatch.setattr(rss, "bilibili_link_prefix", "https://www.bilibili.com/video/")

    config = {"season": [], "series": [], "new": [{"uid": "1", "sid": "100", "type": "season"}]}
    # Must not raise
    rss.generate(config, str(tmp_path))

    xml = (tmp_path / "rss" / "new.xml").read_text()
    assert "<title>OK</title>" in xml
    assert "<title>BROKEN</title>" not in xml


# --- AI 总结：只作用于 new.xml ---


def _write_summary(vdir: Path) -> None:
    _write_json(
        vdir / "summary.json",
        {
            "source": "bilibili-ai",
            "summary": "七名登山客被困会吃人洋馆。",
            "code": 0,
            "fetched_at": "2026-11-12T02:00:00+00:00",
            "chapters": [
                {"start": 1, "title": "开场", "items": [{"start": 18, "text": "设定介绍"}]},
                {"start": 601, "title": "第二段", "items": []},
            ],
        },
    )
    _write_json(vdir / "chapters.json", {"version": "1.2.0", "chapters": []})


def _patch_urls(monkeypatch) -> None:
    monkeypatch.setattr(rss, "RSS_URL_PREFIX", "https://p.example.com/")
    monkeypatch.setattr(rss, "AUDIO_FORMAT", "m4a")
    monkeypatch.setattr(rss, "bilibili_link_prefix", "https://www.bilibili.com/video/")


def test_new_item_uses_ai_summary_and_emits_chapters(monkeypatch, tmp_path: Path):
    base = tmp_path / "bilibili-new"
    _setup_new_channel(
        str(base),
        "100",
        [
            {
                "bvid": "BVaa1",
                "title": "A1",
                "pubdate": 1700000100,
                "duration": 10,
                "pic": "",
                "desc": "UP 原简介",
            },
        ],
    )
    _write_summary(base / "100" / "BVaa1")
    _patch_urls(monkeypatch)

    rss.generate(
        {"season": [], "series": [], "new": [{"uid": "1", "sid": "100", "type": "season"}]},
        str(tmp_path),
    )
    xml = (tmp_path / "rss" / "new.xml").read_text()

    assert "七名登山客被困会吃人洋馆。" in xml
    assert "章节" in xml
    # 小宇宙/Spotify 解析器认的格式：MM:SS，首章 00:00
    assert "00:00 开场" in xml
    assert "00:00:00" not in xml
    assert "10:01 第二段" in xml
    # 要点行不带行首时间戳，避免被当成额外章节
    assert "  · 设定介绍" in xml
    assert "· 00:18" not in xml
    assert "原视频：https://www.bilibili.com/video/BVaa1" in xml
    assert "B站 AI 生成" in xml
    # 摘要超过原简介，不该再出现原简介
    assert "UP 原简介" not in xml
    assert (
        '<podcast:chapters url="https://p.example.com/bilibili-new/100/BVaa1/chapters.json"'
        ' type="application/json+chapters"/>'
    ) in xml


def test_new_item_falls_back_when_no_summary(monkeypatch, tmp_path: Path):
    base = tmp_path / "bilibili-new"
    _setup_new_channel(
        str(base),
        "100",
        [
            {
                "bvid": "BVaa1",
                "title": "A1",
                "pubdate": 1700000100,
                "duration": 10,
                "pic": "",
                "desc": "UP 原简介",
            },
        ],
    )
    _patch_urls(monkeypatch)

    rss.generate(
        {"season": [], "series": [], "new": [{"uid": "1", "sid": "100", "type": "season"}]},
        str(tmp_path),
    )
    xml = (tmp_path / "rss" / "new.xml").read_text()

    assert "<description>UP 原简介</description>" in xml
    assert "podcast:chapters" not in xml


def test_summary_is_ignored_for_season_feeds(monkeypatch, tmp_path: Path):
    base = tmp_path / "bilibili-season"
    _setup_season_channel(
        str(base),
        "598034",
        [
            {
                "bvid": "BV1aa",
                "title": "第一集",
                "desc": "原简介",
                "pubdate": 1700000000,
                "duration": 123,
                "pic": "",
            },
        ],
    )
    _write_summary(base / "598034" / "BV1aa")
    monkeypatch.setattr(rss, "RSS_URL_PREFIX", "https://podcast.example.com/")
    monkeypatch.setattr(rss, "AUDIO_FORMAT", "m4a")
    monkeypatch.setattr(rss, "bilibili_link_prefix", "https://www.bilibili.com/video/")

    rss.generate(
        {"season": [{"uid": "1", "sid": "598034", "type": "season"}], "series": [], "new": []},
        str(tmp_path),
    )
    xml = (tmp_path / "rss" / "season" / "598034.xml").read_text()

    assert "<description>原简介</description>" in xml
    assert "七名登山客" not in xml
    assert "podcast:chapters" not in xml


# --- 缺音频的条目不发布 ---


def test_generate_season_skips_bv_without_audio(monkeypatch, tmp_path: Path):
    """A BV whose audio is gone must not get an enclosure — it would 404."""
    base = tmp_path / "bilibili-season"
    _setup_season_channel(
        str(base),
        "598034",
        [
            {"bvid": "BVok", "title": "OK", "desc": "", "pic": "", "duration": 1, "pubdate": 1},
            {
                "bvid": "BVnoaudio",
                "title": "NOAUDIO",
                "desc": "",
                "pic": "",
                "duration": 2,
                "pubdate": 2,
            },
        ],
    )
    (base / "598034" / "BVnoaudio" / "BVnoaudio.m4a").unlink()

    monkeypatch.setattr(rss, "RSS_URL_PREFIX", "https://p.example.com/")
    monkeypatch.setattr(rss, "AUDIO_FORMAT", "m4a")

    rss.generate({"season": [{"uid": "1", "sid": "598034"}]}, str(tmp_path))

    xml = (tmp_path / "rss" / "season" / "598034.xml").read_text()
    assert "<title>OK</title>" in xml
    assert "<title>NOAUDIO</title>" not in xml
    assert "BVnoaudio" not in xml


def test_generate_season_skips_bv_with_empty_audio(monkeypatch, tmp_path: Path):
    """A zero-byte audio file is as broken as a missing one."""
    base = tmp_path / "bilibili-season"
    _setup_season_channel(
        str(base),
        "598034",
        [
            {
                "bvid": "BVempty",
                "title": "EMPTY",
                "desc": "",
                "pic": "",
                "duration": 1,
                "pubdate": 1,
            },
        ],
    )
    (base / "598034" / "BVempty" / "BVempty.m4a").write_bytes(b"")

    monkeypatch.setattr(rss, "RSS_URL_PREFIX", "https://p.example.com/")
    monkeypatch.setattr(rss, "AUDIO_FORMAT", "m4a")

    rss.generate({"season": [{"uid": "1", "sid": "598034"}]}, str(tmp_path))

    xml = (tmp_path / "rss" / "season" / "598034.xml").read_text()
    assert "<title>EMPTY</title>" not in xml


def test_generate_new_skips_bv_without_audio(monkeypatch, tmp_path: Path):
    """Same rule for the merged new feed."""
    base = tmp_path / "bilibili-new"
    _setup_new_channel(
        str(base),
        "100",
        [
            {"bvid": "BVok", "title": "OK", "pubdate": 1700000200, "duration": 1, "pic": ""},
            {
                "bvid": "BVnoaudio",
                "title": "NOAUDIO",
                "pubdate": 1700000300,
                "duration": 1,
                "pic": "",
            },
        ],
    )
    (base / "100" / "BVnoaudio" / "BVnoaudio.m4a").unlink()

    _patch_urls(monkeypatch)

    rss.generate(
        {"season": [], "series": [], "new": [{"uid": "1", "sid": "100", "type": "season"}]},
        str(tmp_path),
    )

    xml = (tmp_path / "rss" / "new.xml").read_text()
    assert "<title>OK</title>" in xml
    assert "<title>NOAUDIO</title>" not in xml


# --- 缺 bilibili-new/ 目录时不能崩 ---


def test_generate_new_tolerates_missing_channel_dir(monkeypatch, tmp_path: Path):
    """The `new` tree may be absent entirely (e.g. a restore of season feeds only)."""
    _patch_urls(monkeypatch)

    config = {"season": [], "series": [], "new": [{"uid": "1", "sid": "100", "type": "season"}]}
    # Must not raise
    rss.generate(config, str(tmp_path))

    xml = (tmp_path / "rss" / "new.xml").read_text()
    assert "<title>最新视频合集</title>" in xml
    assert "<item>" not in xml


def test_generate_new_tolerates_partial_channel_dirs(monkeypatch, tmp_path: Path):
    """One sid present, one missing — the present one still publishes."""
    base = tmp_path / "bilibili-new"
    _setup_new_channel(
        str(base),
        "100",
        [
            {"bvid": "BVok", "title": "OK", "pubdate": 1700000200, "duration": 1, "pic": ""},
        ],
    )

    _patch_urls(monkeypatch)

    config = {
        "season": [],
        "series": [],
        "new": [
            {"uid": "1", "sid": "100", "type": "season"},
            {"uid": "2", "sid": "200", "type": "season"},
        ],
    }
    rss.generate(config, str(tmp_path))

    xml = (tmp_path / "rss" / "new.xml").read_text()
    assert "<title>OK</title>" in xml
    assert "<itunes:author>UPnew100</itunes:author>" in xml
