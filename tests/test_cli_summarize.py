"""Tests for bilibili_podcast.cli.summarize — _summarize_one() and main() paths.

The contract that matters most here is the tri-state return of
``_summarize_one``: ``True`` (got a summary), ``False`` (this video failed or
has no summary, keep going) and ``None`` (login expired — abort the whole run).
``None`` must propagate to ``main`` as exit code 1 instead of being counted as
a plain failure.
"""

from __future__ import annotations

from pathlib import Path

from bilibili_api.exceptions import ResponseCodeException
from bilibili_api.utils.network import Credential

from bilibili_podcast.bilibili.summary import Summary
from bilibili_podcast.cli.summarize import _summarize_one, _video_dirs, main


def _make_video_dirs(root: Path, sids: dict[str, list[str]]) -> list[Path]:
    """Create ``root/{sid}/{bv}/meta.json`` and return the video dirs."""
    dirs = []
    for sid, bvs in sids.items():
        for bv in bvs:
            d = root / sid / bv
            d.mkdir(parents=True)
            (d / "meta.json").write_text("{}", encoding="utf-8")
            dirs.append(d)
    return dirs


# --------------------------------------------------------------------------
# _video_dirs
# --------------------------------------------------------------------------


def test_video_dirs_only_returns_dirs_with_meta_json(tmp_path: Path):
    _make_video_dirs(tmp_path, {"10": ["BV1", "BV2"], "20": ["BV3"]})
    # 没有 meta.json 的目录必须被忽略
    (tmp_path / "10" / "BV-nometa").mkdir()
    # meta.json 是文件而不是目录 → 不是视频目录
    (tmp_path / "30").mkdir()
    (tmp_path / "30" / "meta.json").write_text("{}", encoding="utf-8")

    found = _video_dirs(tmp_path)

    assert [(p.parent.name, p.name) for p in found] == [
        ("10", "BV1"),
        ("10", "BV2"),
        ("20", "BV3"),
    ]


def test_video_dirs_empty_root(tmp_path: Path):
    assert _video_dirs(tmp_path) == []


# --------------------------------------------------------------------------
# _summarize_one — tri-state return
# --------------------------------------------------------------------------


def test_summarize_one_returns_true_and_embeds_chapters(tmp_path: Path, monkeypatch):
    video_dir = tmp_path / "10" / "BV1"
    video_dir.mkdir(parents=True)
    seen = {}

    def fake_summarize(vd, *, force, retry_days):
        seen["args"] = (vd, force, retry_days)
        return Summary(source="bilibili-ai", summary="有总结", chapters=())

    def fake_embed(vd, bv, audio_format):
        seen["embed"] = (vd, bv, audio_format)
        return True

    monkeypatch.setattr("bilibili_podcast.cli.summarize.summarize_video", fake_summarize)
    monkeypatch.setattr("bilibili_podcast.cli.summarize.embed_chapters", fake_embed)

    assert _summarize_one(video_dir, force=True, retry_days=3) is True
    assert seen["args"] == (video_dir, True, 3)
    # bv 取目录名，audio_format 取全局配置
    assert seen["embed"] == (video_dir, "BV1", "m4a")


def test_summarize_one_returns_none_on_login_expired(tmp_path: Path, monkeypatch):
    """ResponseCodeException (-101) → None，调用方必须中止整轮。"""

    def boom(vd, *, force, retry_days):
        raise ResponseCodeException(code=-101, msg="登录态失效", raw={"code": -101})

    monkeypatch.setattr("bilibili_podcast.cli.summarize.summarize_video", boom)
    monkeypatch.setattr(
        "bilibili_podcast.cli.summarize.embed_chapters",
        lambda *a, **k: pytest_fail_if_called(),
    )

    assert _summarize_one(tmp_path, force=False, retry_days=7) is None


def test_summarize_one_returns_false_on_other_exception(tmp_path: Path, monkeypatch):
    """普通异常 → False：单视频失败不中断整轮。"""

    def boom(vd, *, force, retry_days):
        raise RuntimeError("网络抽风")

    monkeypatch.setattr("bilibili_podcast.cli.summarize.summarize_video", boom)
    monkeypatch.setattr(
        "bilibili_podcast.cli.summarize.embed_chapters",
        lambda *a, **k: pytest_fail_if_called(),
    )

    assert _summarize_one(tmp_path, force=False, retry_days=7) is False


def test_summarize_one_returns_false_when_summary_is_none(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(
        "bilibili_podcast.cli.summarize.summarize_video",
        lambda vd, *, force, retry_days: None,
    )
    monkeypatch.setattr(
        "bilibili_podcast.cli.summarize.embed_chapters",
        lambda *a, **k: pytest_fail_if_called(),
    )

    assert _summarize_one(tmp_path, force=False, retry_days=7) is False


def test_summarize_one_returns_false_when_summary_unavailable(tmp_path: Path, monkeypatch):
    """B站没生成总结：source=none 且既无 summary 也无 chapters → available 为假。"""
    monkeypatch.setattr(
        "bilibili_podcast.cli.summarize.summarize_video",
        lambda vd, *, force, retry_days: Summary(source="none"),
    )
    monkeypatch.setattr(
        "bilibili_podcast.cli.summarize.embed_chapters",
        lambda *a, **k: pytest_fail_if_called(),
    )

    assert _summarize_one(tmp_path, force=False, retry_days=7) is False


def test_summarize_one_available_via_chapters_only(tmp_path: Path, monkeypatch):
    """只有章节没有正文也算 available —— 不能漏掉这条。"""
    from bilibili_podcast.bilibili.summary import Chapter

    monkeypatch.setattr(
        "bilibili_podcast.cli.summarize.summarize_video",
        lambda vd, *, force, retry_days: Summary(
            source="bilibili-ai", chapters=(Chapter(start=0, title="开场"),)
        ),
    )
    embedded = []
    monkeypatch.setattr(
        "bilibili_podcast.cli.summarize.embed_chapters",
        lambda vd, bv, fmt: embedded.append((vd, bv, fmt)) or True,
    )

    assert _summarize_one(tmp_path, force=False, retry_days=7) is True
    assert embedded == [(tmp_path, tmp_path.name, "m4a")]


def pytest_fail_if_called():
    raise AssertionError("embed_chapters 不该在拿不到总结时被调用")


# --------------------------------------------------------------------------
# main
# --------------------------------------------------------------------------


def _patch_common(monkeypatch, tmp_path: Path, *, credential):
    monkeypatch.setattr("bilibili_podcast.cli.summarize.load_active_config", lambda p: {})
    monkeypatch.setattr("bilibili_podcast.cli.summarize.load_credential", lambda: credential)
    monkeypatch.setattr("bilibili_podcast.cli.summarize.time.sleep", lambda s: None)


def test_main_returns_zero_when_root_missing(tmp_path: Path, monkeypatch):
    _patch_common(monkeypatch, tmp_path, credential=Credential(sessdata="x"))
    # bilibili-new 不存在
    code = main(["--config", "dummy.yaml", "--output-root", str(tmp_path)])
    assert code == 0


def test_main_returns_one_without_sessdata(tmp_path: Path, monkeypatch):
    _make_video_dirs(tmp_path / "bilibili-new", {"10": ["BV1"]})
    _patch_common(monkeypatch, tmp_path, credential=None)
    # load_credential 返回 None（没配 cookie）

    assert main(["--config", "dummy.yaml", "--output-root", str(tmp_path)]) == 1


def test_main_returns_one_when_credential_lacks_sessdata(tmp_path: Path, monkeypatch):
    """有 cookie 但没有 SESSDATA 字段 → 同样必须拒绝，不能匿名去刷接口。"""
    _make_video_dirs(tmp_path / "bilibili-new", {"10": ["BV1"]})
    _patch_common(monkeypatch, tmp_path, credential=Credential(bili_jct="x"))

    assert main(["--config", "dummy.yaml", "--output-root", str(tmp_path)]) == 1


def test_main_counts_available_and_skips_sleep_after_last(tmp_path: Path, monkeypatch):
    root = tmp_path / "bilibili-new"
    _make_video_dirs(root, {"10": ["BV1", "BV2"], "20": ["BV3"]})
    _patch_common(monkeypatch, tmp_path, credential=Credential(sessdata="x"))

    slept = []
    monkeypatch.setattr("bilibili_podcast.cli.summarize.time.sleep", lambda s: slept.append(s))
    # 3 个视频：BV1 拿到总结，BV2 没有，BV3 拿到总结
    outcomes = {"BV1": True, "BV2": False, "BV3": True}
    monkeypatch.setattr(
        "bilibili_podcast.cli.summarize._summarize_one",
        lambda vd, *, force, retry_days: outcomes[vd.name],
    )

    assert main(["--config", "dummy.yaml", "--output-root", str(tmp_path)]) == 0
    # 最后一个视频之后不该再 sleep
    assert len(slept) == 2


def test_main_aborts_with_one_on_login_expired(tmp_path: Path, monkeypatch):
    """_summarize_one 返回 None → 立刻 return 1，后面的视频不再处理。"""
    root = tmp_path / "bilibili-new"
    _make_video_dirs(root, {"10": ["BV1", "BV2", "BV3"]})
    _patch_common(monkeypatch, tmp_path, credential=Credential(sessdata="x"))

    called = []

    def fake_one(vd, *, force, retry_days):
        called.append(vd.name)
        return None if vd.name == "BV2" else True

    monkeypatch.setattr("bilibili_podcast.cli.summarize._summarize_one", fake_one)

    assert main(["--config", "dummy.yaml", "--output-root", str(tmp_path)]) == 1
    # BV3 不该被处理
    assert called == ["BV1", "BV2"]


def test_main_passes_force_and_retry_days(tmp_path: Path, monkeypatch):
    _make_video_dirs(tmp_path / "bilibili-new", {"10": ["BV1"]})
    _patch_common(monkeypatch, tmp_path, credential=Credential(sessdata="x"))

    seen = {}

    def fake_one(vd, *, force, retry_days):
        seen["force"] = force
        seen["retry_days"] = retry_days
        return True

    monkeypatch.setattr("bilibili_podcast.cli.summarize._summarize_one", fake_one)

    assert (
        main(
            [
                "--config",
                "dummy.yaml",
                "--output-root",
                str(tmp_path),
                "--force",
                "--retry-days",
                "1",
            ]
        )
        == 0
    )
    assert seen == {"force": True, "retry_days": 1}


def test_main_sleep_uses_cli_value(tmp_path: Path, monkeypatch):
    _make_video_dirs(tmp_path / "bilibili-new", {"10": ["BV1", "BV2"]})
    _patch_common(monkeypatch, tmp_path, credential=Credential(sessdata="x"))

    slept = []
    monkeypatch.setattr("bilibili_podcast.cli.summarize.time.sleep", lambda s: slept.append(s))
    monkeypatch.setattr(
        "bilibili_podcast.cli.summarize._summarize_one",
        lambda vd, *, force, retry_days: True,
    )

    assert main(["--config", "dummy.yaml", "--output-root", str(tmp_path), "--sleep", "0"]) == 0
    assert slept == [0.0]


def test_main_defaults_retry_days_to_module_constant(tmp_path: Path, monkeypatch):
    from bilibili_podcast.bilibili.summary import RETRY_AFTER_DAYS

    _make_video_dirs(tmp_path / "bilibili-new", {"10": ["BV1"]})
    _patch_common(monkeypatch, tmp_path, credential=Credential(sessdata="x"))

    seen = {}
    monkeypatch.setattr(
        "bilibili_podcast.cli.summarize._summarize_one",
        lambda vd, *, force, retry_days: seen.update(retry_days=retry_days) or True,
    )

    main(["--config", "dummy.yaml", "--output-root", str(tmp_path)])
    assert seen["retry_days"] == RETRY_AFTER_DAYS
