"""把章节写进音频文件本身（MP4 chapter track）。

RSS 的 ``<podcast:chapters>`` 只有 iOS/iPadOS 26.2+ 才读，文件内嵌章节从
2005 年起所有版本都认——这是「别人的播客都能看到时间轴」的原因。
只 remux 不重编码，返回 True 表示文件被改写。

测试用 ``monkeypatch.setattr(mod.subprocess, "run", fake_run)`` 替换 ``run``：
它打的是 ``subprocess`` 模块对象上的属性，所以这里必须是 ``subprocess.run(...)``
（调用时查属性），而不是 ``from subprocess import run``——后者会把函数对象
绑死，patch 打空且测试静默失效。门面包必须继续暴露 ``subprocess``。
"""

from __future__ import annotations

import hashlib
import json
import subprocess
import tempfile
from pathlib import Path

from botocore.exceptions import ClientError

from bilibili_podcast.bilibili.loudness import ffprobe_duration_cmd, parse_duration
from bilibili_podcast.bilibili.summary._model import Summary, chapters_payload, public_chapters
from bilibili_podcast.bilibili.summary._store import PathLike, load_summary
from bilibili_podcast.logger import get_logger
from bilibili_podcast.store import as_local_path, is_remote, stage_for

logger = get_logger()

#: 内嵌章节完成标记，内容是章节 payload 的 md5——章节变了就重新 mux。
EMBED_MARKER = "chapters.embedded"


def _ffmetadata(summary: Summary, duration: float) -> str:
    """生成 ffmpeg 的 FFMETADATA 文本（章节写入 MP4 chapter track）。"""
    chapters = public_chapters(summary)
    lines = [";FFMETADATA1"]
    for index, chapter in enumerate(chapters):
        start = float(chapter.start)
        end = float(chapters[index + 1].start) if index + 1 < len(chapters) else duration
        if end <= start:
            continue
        lines += [
            "[CHAPTER]",
            "TIMEBASE=1/1000",
            f"START={int(start * 1000)}",
            f"END={int(end * 1000)}",
            f"title={chapter.title}",
        ]
    return "\n".join(lines) + "\n"


def _audio_duration(path: Path) -> float:
    """用 ffprobe 取音频时长（秒）；失败返回 0。

    命令行与解析复用 ``loudness`` 的公共实现，两处参数不会各改各的；实际执行
    仍用本模块的 ``subprocess``（测试会替换它）。
    """
    try:
        out = subprocess.run(
            ffprobe_duration_cmd(path),
            capture_output=True,
            text=True,
            timeout=60,
            check=True,
        )
        return parse_duration(out.stdout)
    except (OSError, subprocess.SubprocessError, ValueError):
        return 0.0


def _embed_chapters_local(audio: Path, summary: Summary, bv: str) -> bool:
    """在本地音频文件上写入章节，返回是否改写成功。

    ``audio`` 必须是真实本地路径：ffmpeg 要就地重写它（先写 ``.tmp`` 再
    ``replace`` 回原位），所以对象存储后端要先把它拉到本地工作目录。
    """
    duration = _audio_duration(audio)
    if duration <= 0:
        logger.warning(f"===> {bv}: cannot read audio duration, skip chapter embedding")
        return False

    with tempfile.TemporaryDirectory(prefix="b2p-chapters-") as tmpdir:
        meta_path = Path(tmpdir) / "chapters.txt"
        meta_path.write_text(_ffmetadata(summary, duration), encoding="utf-8")
        out_tmp = audio.with_suffix(".tmp" + audio.suffix)
        try:
            subprocess.run(
                [
                    "ffmpeg",
                    "-y",
                    "-loglevel",
                    "error",
                    "-i",
                    str(audio),
                    "-i",
                    str(meta_path),
                    "-map",
                    "0",
                    "-map_metadata",
                    "1",
                    "-map_chapters",
                    "1",
                    "-c",
                    "copy",
                    str(out_tmp),
                ],
                check=True,
                timeout=600,
            )
            out_tmp.replace(audio)
        except (OSError, subprocess.SubprocessError) as e:
            out_tmp.unlink(missing_ok=True)
            logger.error(f"===> {bv}: failed to embed chapters: {e}")
            return False
    return True


def embed_chapters(video_dir: PathLike, bv: str, audio_format: str) -> bool:
    """把章节写进音频文件本身（MP4 chapter track）。

    本地后端：直接在 ``video_dir`` 里改写音频，行为与改造前完全一致。
    对象存储后端：远端对象不能就地重写，所以先拉到本地临时目录做 remux，
    再把成品音频上传回去。
    """
    audio = video_dir / f"{bv}.{audio_format}"
    summary = load_summary(video_dir)
    if summary is None or not summary.chapters or not audio.is_file():
        return False

    payload = json.dumps(chapters_payload(summary, bv), ensure_ascii=False)
    marker = video_dir / EMBED_MARKER
    digest = hashlib.new("md5", payload.encode("utf-8"), usedforsecurity=False).hexdigest()
    if marker.is_file() and marker.read_text(encoding="utf-8").strip() == digest:
        return False

    # ``is_remote`` 收 Any 返回 bool，mypy 无法据此把 ``audio`` 收窄成
    # ``Path``，所以走显式转换入口。
    if is_remote(audio):
        # 对象存储：拉音频到本地工作目录 → remux → 传回同一个 key。
        with stage_for(video_dir) as stage:
            try:
                local_audio = stage.fetch(audio.name, audio)
            except (OSError, ClientError) as e:
                logger.error(f"===> {bv}: cannot fetch audio for chapter embedding: {e}")
                return False
            if not _embed_chapters_local(local_audio, summary, bv):
                return False
            try:
                stage.put(local_audio)
            except (OSError, ClientError) as e:
                logger.error(f"===> {bv}: cannot upload audio with chapters: {e}")
                return False
    else:
        if not _embed_chapters_local(as_local_path(audio), summary, bv):
            return False

    marker.write_text(digest, encoding="utf-8")
    logger.info(f"===> {bv}: embedded {len(public_chapters(summary))} chapters into audio")
    return True
