"""读落盘的 summary.json / 写 summary.json + chapters.json。

写侧遵守「内容不变就不重写」——否则每轮跑都会产生新的 mtime/size，触发
对象存储整轮重传。
"""

from __future__ import annotations

import json
from pathlib import Path

from botocore.exceptions import ClientError

from bilibili_podcast.bilibili.summary._model import (
    CHAPTERS_FILE,
    SUMMARY_FILE,
    Summary,
    chapters_payload,
    from_payload,
    to_payload,
)
from bilibili_podcast.logger import get_logger
from bilibili_podcast.store import StorePath

logger = get_logger()

#: 本地后端是 ``pathlib.Path``，对象存储后端是 ``S3Path``；两者都能 ``/``、
#: ``is_file()``、``read_text()``、``write_text()``、``unlink()``，因此同一份
#: 逻辑可以在两种后端上跑。
PathLike = Path | StorePath


def load_summary(video_dir: PathLike) -> Summary | None:
    path = video_dir / SUMMARY_FILE
    if not path.is_file():
        return None
    try:
        return from_payload(json.loads(path.read_text(encoding="utf-8")))
    except (OSError, ClientError, json.JSONDecodeError, TypeError, ValueError) as e:
        # 对象存储后端抛 botocore ClientError（不是 OSError 子类）。
        logger.warning(f"===> ignoring unreadable {path}: {e}")
        return None


def _write_if_changed(path: PathLike, text: str) -> bool:
    """内容一致就不重写——避免每轮跑出新的 mtime/size 触发 R2 重传。"""
    if path.is_file():
        try:
            if path.read_text(encoding="utf-8") == text:
                return False
        except (OSError, ClientError) as e:
            logger.debug(f"===> cannot read {path} for comparison, rewriting: {e}")
    path.write_text(text, encoding="utf-8")
    return True


def write_summary(video_dir: PathLike, summary: Summary, *, bv: str) -> None:
    """落盘 summary.json / chapters.json；渲染规则变化时下一次运行会自愈。"""
    video_dir.mkdir(parents=True, exist_ok=True)
    _write_if_changed(
        video_dir / SUMMARY_FILE,
        json.dumps(to_payload(summary), ensure_ascii=False, indent=2),
    )
    chapters_path = video_dir / CHAPTERS_FILE
    if summary.chapters:
        _write_if_changed(
            chapters_path,
            json.dumps(chapters_payload(summary, bv), ensure_ascii=False, indent=2),
        )
    else:
        chapters_path.unlink(missing_ok=True)
