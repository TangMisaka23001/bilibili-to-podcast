"""Tests for bilibili_podcast.cli.prune — main() and _scan paths."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock, patch

from bilibili_podcast.cli import prune as prune_mod
from bilibili_podcast.cli.prune import _scan, main
from bilibili_podcast.config_loader import ConfigError


def test_scan_returns_stale_sids(tmp_path: Path):
    (tmp_path / "bilibili-season" / "10").mkdir(parents=True)
    (tmp_path / "bilibili-season" / "20").mkdir()
    (tmp_path / "bilibili-season" / "not-a-dir").touch()

    names, paths = _scan(tmp_path, "season", {"10"})

    assert names == ["20"]
    assert len(paths) == 1
    assert paths[0] == tmp_path / "bilibili-season" / "20"


def test_scan_empty_dir(tmp_path: Path):
    names, _paths = _scan(tmp_path, "season", set())
    assert names == []


def test_main_dry_run_prints_and_does_not_delete(tmp_path: Path, monkeypatch):
    (tmp_path / "bilibili-season" / "999").mkdir(parents=True)
    monkeypatch.setattr(
        "bilibili_podcast.cli.prune.load_active_config",
        lambda p: {
            "season": [{"uid": "1", "sid": "10", "type": "season"}],
            "series": [],
        },
    )

    with patch("builtins.print") as mock_print:
        exit_code = main(["--config", "dummy.yaml", "--output-root", str(tmp_path), "--dry-run"])

    assert exit_code == 0
    assert (tmp_path / "bilibili-season" / "999").exists()
    printed = "".join(str(c) for c in mock_print.call_args_list)
    assert "999" in printed


def test_main_with_config_error_returns_1(monkeypatch):
    monkeypatch.setattr(
        "bilibili_podcast.cli.prune.load_active_config", MagicMock(side_effect=ConfigError("bad"))
    )

    with patch("builtins.print"):
        exit_code = main(["--config", "dummy.yaml"])

    assert exit_code == 1


def test_main_prunes_and_prints(tmp_path: Path, monkeypatch):
    (tmp_path / "bilibili-season" / "10").mkdir(parents=True)
    (tmp_path / "bilibili-season" / "999").mkdir(parents=True)
    monkeypatch.setattr(
        "bilibili_podcast.cli.prune.load_active_config",
        lambda p: {
            "season": [{"uid": "1", "sid": "10", "type": "season"}],
            "series": [],
        },
    )

    with patch("builtins.print"):
        exit_code = main(["--config", "dummy.yaml", "--output-root", str(tmp_path)])

    assert exit_code == 0
    assert not (tmp_path / "bilibili-season" / "999").exists()
    assert (tmp_path / "bilibili-season" / "10").exists()


def test_do_prune_omits_sids_it_failed_to_delete(tmp_path: Path, monkeypatch):
    """删不掉的 sid 不能进 deleted：那是「已不在磁盘上」的承诺。

    失败项算进去，调用方会以为空间已释放、下轮不再重试。
    """
    for sid in ("10", "20"):
        (tmp_path / "bilibili-season" / sid).mkdir(parents=True)
        (tmp_path / "bilibili-season" / sid / "audio.m4a").write_bytes(b"x")

    real_remove_tree = prune_mod.remove_tree

    def flaky(path):
        if path.name == "10":
            raise PermissionError(13, "Permission denied")
        return real_remove_tree(path)

    monkeypatch.setattr(prune_mod, "remove_tree", flaky)

    deleted = prune_mod._do_prune(tmp_path, {"season": {"999"}, "series": {"999"}, "new": {"999"}})

    assert deleted["season"] == ["20"]
    assert (tmp_path / "bilibili-season" / "10").exists()
    assert not (tmp_path / "bilibili-season" / "20").exists()


def test_main_does_not_print_sids_it_failed_to_delete(tmp_path: Path, monkeypatch):
    """stdout 的 deleted 行同样不能列出删不掉的 sid。"""
    (tmp_path / "bilibili-season" / "10").mkdir(parents=True)
    monkeypatch.setattr(
        "bilibili_podcast.cli.prune.load_active_config",
        lambda p: {"season": [], "series": []},
    )
    monkeypatch.setattr(
        prune_mod,
        "remove_tree",
        MagicMock(side_effect=PermissionError(13, "Permission denied")),
    )

    with patch("builtins.print") as mock_print:
        exit_code = main(["--config", "dummy.yaml", "--output-root", str(tmp_path)])

    assert exit_code == 0
    printed = "".join(str(c) for c in mock_print.call_args_list)
    assert "deleted (season): []" in printed
    assert (tmp_path / "bilibili-season" / "10").exists()
