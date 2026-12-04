"""抓取并落盘单个视频的 AI 总结。

``fetch_conclusion`` 经 ``_facade`` 在**调用时**查找：测试用
``monkeypatch.setattr(mod, "fetch_conclusion", fake)`` 替换门面包上的属性，
若这里写成 ``from ... import fetch_conclusion``，函数对象会被绑死，patch 打空
且测试静默失效。门面包必须继续暴露 ``fetch_conclusion``。
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

from botocore.exceptions import ClientError

from bilibili_podcast.bilibili import summary as _facade
from bilibili_podcast.bilibili.summary._model import Summary, normalize
from bilibili_podcast.bilibili.summary._store import PathLike, load_summary, write_summary
from bilibili_podcast.logger import get_logger

logger = get_logger()

#: 总结抓取失败（``code != 0``）后，隔多少天再重试。
RETRY_AFTER_DAYS = 7


def _is_fresh(summary: Summary, now: datetime, retry_days: int) -> bool:
    if not summary.fetched_at:
        return False
    try:
        fetched = datetime.fromisoformat(summary.fetched_at)
    except ValueError:
        return False
    return now - fetched < timedelta(days=retry_days)


def summarize_video(
    video_dir: PathLike,
    *,
    force: bool = False,
    retry_days: int = RETRY_AFTER_DAYS,
    now: datetime | None = None,
) -> Summary | None:
    """抓取并落盘一个视频的总结；已拿到结果时直接复用，避免每轮重复请求。

    返回 None 表示这个目录不是可处理的视频（缺 meta.json 或缺 cid/owner.mid）。
    """
    meta_path = video_dir / "meta.json"
    if not meta_path.is_file():
        return None
    try:
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
    except (OSError, ClientError, json.JSONDecodeError) as e:
        logger.warning(f"===> cannot read {meta_path}: {e}")
        return None

    bv = meta.get("bvid")
    cid = meta.get("cid")
    up_mid = (meta.get("owner") or {}).get("mid")
    if not (bv and cid and up_mid):
        logger.warning(f"===> {video_dir.name}: meta.json lacks bvid/cid/owner.mid")
        return None

    now = now or datetime.now(UTC)
    existing = load_summary(video_dir)
    if existing is not None and not force:
        if existing.source == "bilibili-ai":
            # 复用已有结果，但按当前渲染规则重写产物（章节归零/截断等改动可自愈）
            write_summary(video_dir, existing, bv=str(bv))
            return existing
        if _is_fresh(existing, now, retry_days):
            write_summary(video_dir, existing, bv=str(bv))
            return existing

    raw = _facade.fetch_conclusion(str(bv), int(cid), int(up_mid))
    summary = normalize(raw, fetched_at=now.isoformat(timespec="seconds"))
    write_summary(video_dir, summary, bv=str(bv))
    if summary.available:
        logger.info(
            f"===> {bv}: summary ok "
            f"({len(summary.summary)} chars, {len(summary.chapters)} chapters)"
        )
    else:
        logger.info(f"===> {bv}: no AI summary available (code={summary.code})")
    return summary
