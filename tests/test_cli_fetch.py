"""Tests for bilibili_podcast.cli.fetch — _refs() mapping and main() wiring.

``_refs`` is the only place that turns the YAML ``type`` string into a
``ChannelType``; an unknown ``type`` raises ``KeyError`` there, which is the
behaviour ``main`` relies on to fail fast instead of silently skipping a
collection.
"""

from __future__ import annotations

from pathlib import Path

from bilibili_podcast.bilibili.channel import ChannelRef, ChannelType
from bilibili_podcast.cli.fetch import _refs, main

# --------------------------------------------------------------------------
# _refs
# --------------------------------------------------------------------------


def test_refs_maps_season_and_series():
    config = {
        "season": [{"type": "season", "uid": "1", "sid": "10"}],
        "series": [{"type": "series", "uid": "2", "sid": "20"}],
    }

    assert _refs(config, "season") == [ChannelRef(type=ChannelType.SEASON, uid="1", sid="10")]
    assert _refs(config, "series") == [ChannelRef(type=ChannelType.SERIES, uid="2", sid="20")]


def test_refs_preserves_order_and_length():
    config = {
        "season": [
            {"type": "season", "uid": "1", "sid": "10"},
            {"type": "season", "uid": "2", "sid": "20"},
            {"type": "season", "uid": "3", "sid": "30"},
        ]
    }

    refs = _refs(config, "season")

    assert [r.sid for r in refs] == ["10", "20", "30"]
    assert all(r.type is ChannelType.SEASON for r in refs)


def test_refs_missing_key_returns_empty():
    assert _refs({}, "new") == []
    assert _refs({"season": []}, "new") == []


def test_refs_empty_list_returns_empty():
    assert _refs({"new": []}, "new") == []


def test_refs_unknown_type_raises_key_error():
    """未知 type 必须炸出来，而不是被静默跳过 —— 否则合集会悄悄不抓。"""
    config = {"season": [{"type": "bogus", "uid": "1", "sid": "10"}]}

    try:
        _refs(config, "season")
    except KeyError as e:
        assert "bogus" in str(e)
    else:
        raise AssertionError("未知 type 应当抛 KeyError")


def test_refs_missing_type_field_raises_key_error():
    config = {"season": [{"uid": "1", "sid": "10"}]}

    try:
        _refs(config, "season")
    except KeyError as e:
        assert "type" in str(e)
    else:
        raise AssertionError("缺 type 字段应当抛 KeyError")


# --------------------------------------------------------------------------
# main
# --------------------------------------------------------------------------


def _config(**sections):
    base = {"season": [], "series": [], "new": []}
    base.update(sections)
    return base


def test_main_concatenates_season_and_series_for_fetch_all(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(
        "bilibili_podcast.cli.fetch.load_active_config",
        lambda p: _config(
            season=[{"type": "season", "uid": "1", "sid": "10"}],
            series=[{"type": "series", "uid": "2", "sid": "20"}],
        ),
    )
    seen = {}
    monkeypatch.setattr(
        "bilibili_podcast.cli.fetch.fetch_all",
        lambda refs, output_root=None: seen.update(all=refs, root=output_root),
    )
    monkeypatch.setattr(
        "bilibili_podcast.cli.fetch.fetch_all_new",
        lambda refs, output_root=None, top_n=5: seen.update(new=refs, top_n=top_n),
    )

    assert main(["--config", "dummy.yaml", "--output-root", str(tmp_path)]) == 0
    # season 在前、series 在后
    assert [r.sid for r in seen["all"]] == ["10", "20"]
    assert [r.type for r in seen["all"]] == [ChannelType.SEASON, ChannelType.SERIES]
    assert seen["new"] == []
    assert seen["root"] == tmp_path


def test_main_passes_top_n_to_fetch_all_new(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(
        "bilibili_podcast.cli.fetch.load_active_config",
        lambda p: _config(new=[{"type": "season", "uid": "3", "sid": "30"}]),
    )
    monkeypatch.setattr("bilibili_podcast.cli.fetch.fetch_all", lambda refs, output_root=None: None)
    seen = {}
    monkeypatch.setattr(
        "bilibili_podcast.cli.fetch.fetch_all_new",
        lambda refs, output_root=None, top_n=5: seen.update(refs=refs, top_n=top_n),
    )

    assert (
        main(
            [
                "--config",
                "dummy.yaml",
                "--output-root",
                str(tmp_path),
                "--new-top-n",
                "2",
            ]
        )
        == 0
    )
    assert seen["top_n"] == 2
    assert [r.sid for r in seen["refs"]] == ["30"]


def test_main_defaults_top_n_to_five(tmp_path: Path, monkeypatch):
    monkeypatch.setattr("bilibili_podcast.cli.fetch.load_active_config", lambda p: _config())
    monkeypatch.setattr("bilibili_podcast.cli.fetch.fetch_all", lambda refs, output_root=None: None)
    seen = {}
    monkeypatch.setattr(
        "bilibili_podcast.cli.fetch.fetch_all_new",
        lambda refs, output_root=None, top_n=5: seen.update(top_n=top_n),
    )

    assert main(["--config", "dummy.yaml", "--output-root", str(tmp_path)]) == 0
    assert seen["top_n"] == 5


def test_main_forwards_backend_to_resolve_root(tmp_path: Path, monkeypatch):
    """--backend s3 必须真的传给 resolve_root，否则产物会落回本地。"""
    monkeypatch.setattr("bilibili_podcast.cli.fetch.load_active_config", lambda p: _config())
    seen = {}
    monkeypatch.setattr(
        "bilibili_podcast.cli.fetch.resolve_root",
        lambda config, output_root, backend: (
            seen.update(output_root=output_root, backend=backend) or tmp_path
        ),
    )
    monkeypatch.setattr("bilibili_podcast.cli.fetch.fetch_all", lambda refs, output_root=None: None)
    monkeypatch.setattr(
        "bilibili_podcast.cli.fetch.fetch_all_new",
        lambda refs, output_root=None, top_n=5: None,
    )

    assert (
        main(
            [
                "--config",
                "dummy.yaml",
                "--output-root",
                str(tmp_path),
                "--backend",
                "s3",
            ]
        )
        == 0
    )
    assert seen == {"output_root": str(tmp_path), "backend": "s3"}


def test_main_propagates_unknown_type(tmp_path: Path, monkeypatch):
    """配置里有未知 type → main 必须抛 KeyError，不能当成空合集跑完。"""
    monkeypatch.setattr(
        "bilibili_podcast.cli.fetch.load_active_config",
        lambda p: _config(season=[{"type": "bogus", "uid": "1", "sid": "10"}]),
    )
    # 真正的 fetch 不该被调用
    monkeypatch.setattr(
        "bilibili_podcast.cli.fetch.fetch_all",
        lambda refs, output_root=None: (_ for _ in ()).throw(
            AssertionError("fetch_all 不该被调用")
        ),
    )

    try:
        main(["--config", "dummy.yaml", "--output-root", str(tmp_path)])
    except KeyError as e:
        assert "bogus" in str(e)
    else:
        raise AssertionError("未知 type 应当从 main 抛出")
