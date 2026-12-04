"""Download direction: materialise the bucket's keys under a local root.

:func:`pull` never deletes locally-only files, so it composes with the fetch
pipeline instead of replacing it.

``_download_one`` is looked up through the package facade on every call: tests
patch ``bilibili_podcast.storage._download_one`` to simulate a failing object
and assert the run reports it, and a direct local reference would bypass that
patch and silently make those tests vacuous.
"""

from __future__ import annotations

import os
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field

from botocore.client import BaseClient

from bilibili_podcast import storage as _facade
from bilibili_podcast.logger import get_logger
from bilibili_podcast.storage._compare import (
    _content_matches,
    _is_intermediate,
    _list_remote,
    _local_path,
)
from bilibili_podcast.storage._metadata import _HASH_SIZE_LIMIT

logger = get_logger()

#: Downloads are network-bound; a small pool keeps a full restore from
#: serialising hundreds of round trips.
_DOWNLOAD_WORKERS = 8


@dataclass
class PullResult:
    """Outcome of a pull: what was downloaded, skipped, and what failed."""

    downloaded: list[str] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)
    failed: list[str] = field(default_factory=list)
    bytes_downloaded: int = 0


def _download_one(
    client: BaseClient,
    bucket_name: str,
    local_root: str,
    key: str,
    remote_size: int,
) -> int:
    """Download a single key; returns the number of bytes written.

    The body is streamed into a ``.part`` file and moved into place only after
    it is complete, so an interrupted run never leaves a truncated file that a
    later size check would mistake for a complete one.
    """
    local_path = _local_path(local_root, key)
    os.makedirs(os.path.dirname(local_path) or ".", exist_ok=True)
    part_path = local_path + ".part"

    written = 0
    response = client.get_object(Bucket=bucket_name, Key=key)
    body = response["Body"]
    try:
        with open(part_path, "wb") as handle:
            for chunk in body.iter_chunks(chunk_size=_HASH_SIZE_LIMIT):
                if not chunk:
                    continue
                handle.write(chunk)
                written += len(chunk)
    finally:
        body.close()

    if remote_size and written != remote_size:
        raise RuntimeError(f"incomplete download: {written}/{remote_size} bytes")

    os.replace(part_path, local_path)
    return written


def _partition_downloads(
    local_root: str,
    remote: dict[str, tuple[int, str]],
    prefixes: tuple[str, ...],
) -> tuple[list[tuple[str, int]], list[str]]:
    """Split the bucket's keys into "must download" and "already up to date".

    Intermediate artefacts (``.part`` / ``.ytdl`` / ``.m4s``) are dropped
    outright: they are never published, so restoring one would only put junk
    back into the local tree.
    """
    keys = sorted(
        key for key, (_size, _etag) in remote.items() if not prefixes or key.startswith(prefixes)
    )
    to_download: list[tuple[str, int]] = []
    to_skip: list[str] = []
    for key in keys:
        if _is_intermediate(key):
            continue
        size, etag = remote[key]
        if _content_matches(_local_path(local_root, key), size, etag):
            to_skip.append(key)
        else:
            to_download.append((key, size))
    return to_download, to_skip


def _download_results(
    fetch: Callable[[tuple[str, int]], tuple[str, int]],
    items: list[tuple[str, int]],
    workers: int,
) -> Iterator[tuple[str, int | Exception]]:
    """Yield ``(key, bytes written | error)`` for every item.

    Both modes report the same shape, so the caller has one loop instead of a
    duplicated try/except pair: the serial mode is a plain generator, the
    parallel mode drains a thread pool. Order is unspecified in parallel mode
    and the caller sorts before reporting.
    """
    if workers <= 1 or len(items) <= 1:
        for item in items:
            try:
                key, written = fetch(item)
            except Exception as e:
                yield item[0], e
            else:
                yield key, written
        return

    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = {pool.submit(fetch, item): item for item in items}
        for future in as_completed(futures):
            key = futures[future][0]
            try:
                _, written = future.result()
            except Exception as e:
                yield key, e
            else:
                yield key, written


def _run_downloads(
    client: BaseClient,
    bucket_name: str,
    local_root: str,
    to_download: list[tuple[str, int]],
    workers: int,
) -> tuple[list[str], list[str], int]:
    """Download every ``(key, size)`` pair; return ``(downloaded, failed, bytes)``.

    A single failure never aborts the run: it is recorded and the remaining
    keys still download, so one bad object cannot block a restore.
    """
    downloaded: list[str] = []
    failed: list[str] = []
    total_bytes = 0

    def fetch(item: tuple[str, int]) -> tuple[str, int]:
        key, size = item
        return key, _facade._download_one(client, bucket_name, local_root, key, size)

    for key, outcome in _download_results(fetch, to_download, workers):
        if isinstance(outcome, Exception):
            logger.error(f"===> failed to download {key}: {outcome}")
            failed.append(key)
        else:
            downloaded.append(key)
            total_bytes += outcome
            logger.info(f"===> downloaded {key}")

    return downloaded, failed, total_bytes


def pull(
    local_root: str,
    bucket_name: str,
    client: BaseClient,
    prefixes: tuple[str, ...] = (),
    workers: int = _DOWNLOAD_WORKERS,
) -> PullResult:
    """Download the bucket's objects under ``local_root``.

    ``prefixes`` restricts the download to keys starting with one of those
    prefixes (e.g. ``("bilibili-season/", "rss/")``); an empty tuple pulls
    everything. Keys whose local file already exists with the same size are
    skipped, which makes the call safe to repeat after an interrupted run.

    Unlike :func:`sync` this never deletes local files that the bucket does
    not have: the bucket is a cache of the published output, not the source of
    truth for a fresh local tree.
    """
    remote = _list_remote(client, bucket_name)
    to_download, to_skip = _partition_downloads(local_root, remote, prefixes)
    downloaded, failed, total_bytes = _run_downloads(
        client, bucket_name, local_root, to_download, workers
    )
    return PullResult(
        downloaded=sorted(downloaded),
        skipped=sorted(to_skip),
        failed=sorted(failed),
        bytes_downloaded=total_bytes,
    )
