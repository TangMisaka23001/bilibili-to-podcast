"""调用 B站 AI 总结接口。

数据源：``x/web-interface/view/conclusion/get``（wbi 签名，**需要登录 Cookie**，
匿名返回 -101）。返回的 ``model_result`` 天然带秒级时间轴：

    {"summary": "...", "outline": [{"title": "...", "timestamp": 1,
      "part_outline": [{"timestamp": 18, "content": "..."}]}]}
"""

from __future__ import annotations

import asyncio

from bilibili_api import video as video_api

from bilibili_podcast.bilibili.credential import load_credential
from bilibili_podcast.bilibili.retry import with_retry


def fetch_conclusion(bv: str, cid: int, up_mid: int) -> dict:
    """调用 B站 AI 总结接口；风控错误由 retry 层退避重试。"""
    credential = load_credential()
    video = video_api.Video(bvid=bv, credential=credential)
    result = asyncio.run(
        with_retry(lambda: video.get_ai_conclusion(cid=cid, up_mid=up_mid))
    )
    if not isinstance(result, dict):
        raise TypeError(f"unexpected conclusion response: {type(result).__name__}")
    return result
