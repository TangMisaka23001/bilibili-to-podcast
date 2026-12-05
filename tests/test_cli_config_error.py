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
from bilibili_podcast.config_loader import ConfigError, load_yaml_config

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


#: 语法层面坏掉的 YAML —— 缩进错一个 tab、未闭合的 flow 序列都是手工编辑的常见结果。
_BROKEN_YAML = {
    "flow 未闭合": "a: [unclosed\n  b: {\n",
    "tab 缩进": "a:\n\t- 1\n",
}


@pytest.mark.parametrize("content", _BROKEN_YAML.values(), ids=list(_BROKEN_YAML))
def test_broken_yaml_surfaces_as_config_error(content, tmp_path):
    """YAML 语法错误归入 ConfigError，而非让 yaml 库的异常冒到解释器。

    ``_read_yaml`` 早已为「顶层非映射」抛 ConfigError，语法错误只是漏掉的一类；
    同模块 ``load_active_config`` 也已把 ``parse_sources`` 的 ValueError 转成
    ConfigError。异常类型统一后，八个入口的 ``except ConfigError`` 才真正覆盖
    「配置文件写坏了」这一整类用户错误。
    """
    path = tmp_path / "config.yaml"
    path.write_text(content, encoding="utf-8")

    with pytest.raises(ConfigError, match="not valid YAML") as excinfo:
        load_yaml_config(path)

    # 原始 yaml 错误的定位信息必须保留 —— 用户要靠它找出缩进错在哪一行，
    # 只说「不是合法 YAML」等于没给可操作信息。
    assert str(path) in str(excinfo.value)
    assert "line" in str(excinfo.value) or "column" in str(excinfo.value), (
        f"original yaml location detail was dropped: {excinfo.value}"
    )


def test_non_utf8_config_surfaces_as_config_error(tmp_path):
    """用 latin-1 保存的 config.yaml 归入 ConfigError，而非 UnicodeDecodeError。"""
    path = tmp_path / "config.yaml"
    path.write_bytes(b"RSS_URL_PREFIX: \xff\xfe\n")

    with pytest.raises(ConfigError, match="not valid UTF-8"):
        load_yaml_config(path)


def test_broken_yaml_reaches_cli_as_single_line(tmp_path, capsys):
    """端到端：坏 YAML 走完整个入口，得到单行 ``error:`` 而非 traceback。

    这是本轮改动的用户可见目标 —— 八个入口的 ``except ConfigError`` 早已就位，
    只差让坏 YAML 也能命中它。
    """
    (tmp_path / "config.yaml").write_text("a: [unclosed\n  b: {\n", encoding="utf-8")

    exit_code = fetch.main(
        ["--config", str(tmp_path / "config.yaml"), "--output-root", str(tmp_path / "out")]
    )

    assert exit_code == 1
    out = capsys.readouterr()
    message = (out.out + out.err).strip()
    assert message.startswith("error: "), f"expected a single readable line, got: {message!r}"
    assert "not valid YAML" in message
    assert "Traceback" not in message


def test_readable_yaml_is_still_parsed(tmp_path):
    """回归护栏：合法 YAML 与几个边界形态的解析结果不变。

    ``or {}`` 让空文件与纯注释返回空 dict；``a:`` 值为 None 属合法 YAML。
    这三种一旦被误拦，``b2p-size`` 之类不要求 sources.json 的入口会从
    rc=0 变成 rc=1。
    """
    for content, expected in (
        ("", {}),
        ("# nothing\n", {}),
        ("null\n", {}),
        ("a: 1\n", {"a": 1}),
        ("a:\n", {"a": None}),
    ):
        path = tmp_path / "config.yaml"
        path.write_text(content, encoding="utf-8")
        assert load_yaml_config(path) == expected, f"regression for {content!r}"
