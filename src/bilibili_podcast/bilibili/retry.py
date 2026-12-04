"""Retry policy for B站 risk-control responses (HTTP 412 / API -352).

Shared by every module that talks to bilibili_api, so the backoff policy lives
in exactly one place. Only idempotent GET-style calls should be wrapped.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any

from bilibili_api.exceptions import NetworkException, ResponseCodeException

from bilibili_podcast.logger import get_logger

logger = get_logger()

RETRY_ATTEMPTS = 3
RETRY_BASE_DELAY = 1.0
_RETRYABLE_HTTP_STATUS = frozenset({412, 429})
# -352/-412 是风控；-503 是 B 站服务端临时不可用，属于同类的"稍后重试"。
_RETRYABLE_API_CODES = frozenset({-352, -412, -503})


def is_retryable(exc: Exception) -> bool:
    """Whether ``exc`` is a risk-control response worth retrying."""
    if isinstance(exc, NetworkException):
        return exc.status in _RETRYABLE_HTTP_STATUS
    if isinstance(exc, ResponseCodeException):
        return exc.code in _RETRYABLE_API_CODES
    return False


async def with_retry(
    call: Callable[..., Awaitable[Any]],
    *,
    attempts: int = RETRY_ATTEMPTS,
    base_delay: float = RETRY_BASE_DELAY,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
) -> Any:
    """Await ``call()``, retrying risk-control errors with exponential backoff.

    ``call`` is always invoked with no arguments, so ``Callable[[], ...]`` would be
    the precise type. It is written as ``Callable[..., ...]`` because the one caller
    that paginates passes a lambda with a default argument (``lambda pn=pn: ...``),
    which mypy refuses to infer against an empty parameter list
    ("Cannot infer type of lambda"). Widening the parameter list keeps every call
    site type-checked without weakening the awaited-return contract.

    The return type is ``Any`` rather than a TypeVar: ``call``'s result is handed
    straight to callers that re-validate it (see ``channel._require_dict``), so a
    TypeVar would promise more than this function checks.
    """
    for attempt in range(attempts):
        try:
            return await call()
        except Exception as exc:
            if not is_retryable(exc):
                raise
            if attempt == attempts - 1:
                logger.error(f"===> risk control persisted after {attempts} attempts: {exc}")
                raise
            delay = base_delay * (2**attempt)
            logger.warning(f"===> risk control, retrying in {delay:.0f}s: {exc}")
            await sleep(delay)
