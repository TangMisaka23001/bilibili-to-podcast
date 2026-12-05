"""每个 CLI 入口在配置非法时都要给出可读报错，而不是抛 49 行 traceback。

``prune`` 与 ``pull`` 早已把 ``ConfigError`` 收敛成 ``error: ...`` 加退出码 1，
其余入口原先让它一路冒到解释器。这组测试把六个入口的行为锁在同一形态上：
配置非法 → 打印 ``error: `` 开头的单行消息 → 返回 1。

配置由真实的坏文件触发（而不是 mock 掉 loader），因此同时覆盖了
``load_active_config`` 与 ``load_yaml_config`` 两条加载路径的报错传播。
"""

from __future__ import annotations

import json

import pytest

from bilibili_podcast.cli import fetch, gen_index, rss_cmd, size, summarize, sync

#: 这些入口读取 sources.json，文件缺失即 ``ConfigError``。
_ACTIVE_CONFIG_ENTRIES = (fetch, rss_cmd, summarize, gen_index, sync)


def _write_bad_sources(tmp_path):
    """写一个存在但内容非法的 sources.json —— 命中 ``must be an object``。"""
    path = tmp_path / "sources.json"
    path.write_text(json.dumps([1, 2]), encoding="utf-8")
    return path


def _write_bad_config(tmp_path):
    """写一个顶层不是映射的 config.yaml —— 命中 ``must be a mapping``。"""
    path = tmp_path / "config.yaml"
    path.write_text("- 1\n- 2\n", encoding="utf-8")
    return path


@pytest.mark.parametrize("module", _ACTIVE_CONFIG_ENTRIES, ids=lambda m: m.__name__)
def test_entry_reports_config_error_instead_of_traceback(module, tmp_path, capsys):
    """非法 sources.json → 返回 1，stderr/stdout 只有一行 ``error:``。"""
    _write_bad_sources(tmp_path)

    exit_code = module.main(
        ["--config", str(tmp_path / "config.yaml"), "--output-root", str(tmp_path / "out")]
    )

    assert exit_code == 1
    out = capsys.readouterr()
    message = (out.out + out.err).strip()
    assert message.startswith("error: "), f"expected a single readable line, got: {message!r}"
    # 收敛后的报错不该再带 traceback 帧。
    assert "Traceback" not in message


def test_size_reports_config_error_instead_of_traceback(tmp_path, capsys):
    """``size`` 走 ``load_yaml_config``，顶层非映射同样收敛成单行报错。"""
    _write_bad_config(tmp_path)

    exit_code = size.main(
        ["--config", str(tmp_path / "config.yaml"), "--output-root", str(tmp_path / "out")]
    )

    assert exit_code == 1
    out = capsys.readouterr()
    message = (out.out + out.err).strip()
    assert message.startswith("error: "), f"expected a single readable line, got: {message!r}"
    assert "Traceback" not in message


def test_size_still_accepts_missing_config(tmp_path, capsys):
    """回归护栏：``size`` 不要求 sources.json，缺配置仍返回 0 且不报错。

    这是本轮改动最容易被误伤的行为 —— 给 ``size`` 加 try/except 时若把
    ``load_yaml_config`` 的「文件不存在 → 返回 {}」也拦下，退出码会从 0 变 1。
    """
    exit_code = size.main(
        ["--config", str(tmp_path / "absent.yaml"), "--output-root", str(tmp_path / "out")]
    )

    assert exit_code == 0
    out = capsys.readouterr()
    assert "error:" not in (out.out + out.err)
