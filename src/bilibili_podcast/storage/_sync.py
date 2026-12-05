"""Upload direction: mirror a local root directory into the bucket.

After :func:`sync` returns, the bucket's keys are exactly the local root's
relative file paths. Keys are uploaded when local-only, when their size
changed, or when forced (see ``force_prefixes`` / ``force_keys``); remote-only
keys are deleted.
"""

from __future__ import annotations

import os
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field

from botocore.client import BaseClient
from botocore.exceptions import ClientError

from bilibili_podcast.logger import get_logger
from bilibili_podcast.storage._compare import (
    _content_matches,
    _is_intermediate,
    _list_remote,
    _top_dir,
)
from bilibili_podcast.storage._metadata import _upload_args

logger = get_logger()

#: Uploads are network-bound; a small pool keeps a first full sync from
#: serialising thousands of round trips.
_UPLOAD_WORKERS = 8


@dataclass
class SyncResult:
    uploaded: list[str] = field(default_factory=list)
    deleted: list[str] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)
    failed: list[str] = field(default_factory=list)


def _walk_local_keys(local_root: str) -> tuple[dict[str, int], list[str]]:
    """Map every local file's relative key to its size in bytes.

    Download artefacts are left out: they are not part of the published
    output, so they must not be uploaded — and they must not make the
    bucket keep a stale copy either (see :func:`sync`'s mirror deletion).

    Returns ``(sizes, unreadable)``. A file whose size cannot be read is
    reported in ``unreadable`` instead of being dropped: a key missing from
    ``sizes`` is indistinguishable from a deleted file, and :func:`sync`
    deletes remote-only keys, so silently skipping it would erase the remote
    object because of a transient stat failure (permissions, a network mount,
    a concurrent rename).
    """
    sizes: dict[str, int] = {}
    unreadable: list[str] = []
    for root, _, files in os.walk(local_root):
        for name in files:
            abs_path = os.path.join(root, name)
            rel = os.path.relpath(abs_path, local_root)
            key = rel.replace(os.sep, "/")
            if _is_intermediate(key):
                logger.info(f"===> skipping intermediate file {key}")
                continue
            try:
                sizes[key] = os.path.getsize(abs_path)
            except OSError as e:
                logger.error(f"===> failed to stat {key}: {e}")
                unreadable.append(key)
    return sizes, sorted(unreadable)


def _upload_all(
    client: BaseClient,
    bucket_name: str,
    local_root: str,
    keys: list[str],
    workers: int = _UPLOAD_WORKERS,
) -> tuple[list[str], list[str]]:
    """Upload ``keys`` concurrently; returns ``(uploaded, failed)``, both sorted."""
    uploaded: list[str] = []
    failed: list[str] = []

    def upload(key: str) -> None:
        local_path = os.path.join(local_root, key.replace("/", os.sep))
        client.upload_file(local_path, bucket_name, key, ExtraArgs=_upload_args(key))

    if workers <= 1 or len(keys) <= 1:
        for key in keys:
            try:
                upload(key)
            except Exception as e:
                logger.error(f"===> failed to upload {key}: {e}")
                failed.append(key)
            else:
                uploaded.append(key)
                logger.info(f"===> uploaded {key}")
        return sorted(uploaded), sorted(failed)

    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = {pool.submit(upload, key): key for key in keys}
        for future in as_completed(futures):
            key = futures[future]
            try:
                future.result()
            except Exception as e:
                logger.error(f"===> failed to upload {key}: {e}")
                failed.append(key)
            else:
                uploaded.append(key)
                logger.info(f"===> uploaded {key}")
    return sorted(uploaded), sorted(failed)


def _needs_upload(
    key: str,
    local_path: str,
    remote: dict[str, tuple[int, str]],
    force_prefixes: tuple[str, ...],
    force_keys: tuple[str, ...],
    force_suffixes: tuple[str, ...] = (),
) -> bool:
    if key in force_keys or _top_dir(key) in force_prefixes:
        return True
    if force_suffixes and key.endswith(force_suffixes):
        return True
    if key not in remote:
        return True

    remote_size, remote_etag = remote[key]
    return not _content_matches(local_path, remote_size, remote_etag)


def _delete_all(
    client: BaseClient,
    bucket_name: str,
    keys: list[str],
) -> tuple[list[str], list[str]]:
    """Delete ``keys``; returns ``(deleted, failed)``, both in ``keys`` order."""
    deleted: list[str] = []
    failed: list[str] = []
    for key in keys:
        try:
            client.delete_object(Bucket=bucket_name, Key=key)
        except ClientError as e:
            logger.error(f"===> failed to delete {key}: {e}")
            failed.append(key)
            continue
        deleted.append(key)
        logger.info(f"===> deleted {key}")
    return deleted, failed


def _plan_mirror(
    local_root: str,
    local_sizes: dict[str, int],
    remote: dict[str, tuple[int, str]],
    force_prefixes: tuple[str, ...],
    force_keys: tuple[str, ...],
    force_suffixes: tuple[str, ...],
) -> tuple[list[str], list[str], list[str]]:
    """Decide which keys to upload, delete, and skip; all three sorted.

    ``to_delete`` is derived from ``remote`` minus ``local_sizes``, so any key
    the caller could not stat is in here. The caller must subtract those before
    deleting anything: a key missing from ``local_sizes`` is indistinguishable
    from a deleted file.
    """
    to_upload = sorted(
        key
        for key in local_sizes
        if _needs_upload(
            key,
            os.path.join(local_root, key.replace("/", os.sep)),
            remote,
            force_prefixes,
            force_keys,
            force_suffixes,
        )
    )
    to_delete = sorted(set(remote) - set(local_sizes))
    to_skip = sorted(set(local_sizes) - set(to_upload))
    return to_upload, to_delete, to_skip


def sync(
    local_root: str,
    bucket_name: str,
    client: BaseClient,
    force_prefixes: tuple[str, ...] = (),
    force_keys: tuple[str, ...] = (),
    force_suffixes: tuple[str, ...] = (),
) -> SyncResult:
    """Mirror local_root to bucket.

    ``force_prefixes`` re-uploads every key under those top-level directories;
    ``force_keys`` re-uploads exact keys (e.g. ``index.html``, whose content
    changes every run but whose size may not); ``force_suffixes`` re-uploads
    keys by suffix (e.g. ``chapters.json``, so a Content-Type fix reaches
    objects whose bytes did not change).

    A local file whose size cannot be read is reported in ``failed`` and left
    alone: it is neither uploaded nor counted as remote-only, so a transient
    stat failure can never delete the remote object.
    """
    local_sizes, unreadable = _walk_local_keys(local_root)
    remote = _list_remote(client, bucket_name)

    to_upload, to_delete, to_skip = _plan_mirror(
        local_root, local_sizes, remote, force_prefixes, force_keys, force_suffixes
    )
    # A stat failure must never look like a deletion, so drop those keys from
    # the delete set before any object is removed from the bucket.
    to_delete = sorted(set(to_delete) - set(unreadable))

    uploaded, upload_failed = _upload_all(client, bucket_name, local_root, to_upload)
    deleted, delete_failed = _delete_all(client, bucket_name, to_delete)

    return SyncResult(
        uploaded=uploaded,
        deleted=deleted,
        skipped=to_skip,
        # Upload failures come first (sorted), then delete failures: a caller
        # reading this list needs to know which side broke.
        failed=sorted(upload_failed + unreadable) + delete_failed,
    )
