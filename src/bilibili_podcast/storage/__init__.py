"""S3 (Cloudflare R2) mirror: sync a local root into a bucket, or pull it back.

Split by direction: :mod:`bilibili_podcast.storage._sync` uploads and prunes
remote-only keys, :mod:`bilibili_podcast.storage._pull` downloads without ever
deleting local files. :mod:`bilibili_podcast.storage._compare` holds what both
need (key listing, local-vs-remote comparison) and
:mod:`bilibili_podcast.storage._metadata` the shared object headers.

This module is the public surface. ``make_s3_client``, ``sync``, ``pull``,
``SyncResult`` and ``PullResult`` are re-exported so callers keep importing
``bilibili_podcast.storage`` unchanged. The five private names in ``__all__``
are re-exported because callers and tests import them from this path; the rest
of the internals stay private to the package.

Import order matters: submodules resolve ``from bilibili_podcast import storage
as _facade`` and read ``_md5`` / ``_download_one`` off it at call time, so the
re-exports below must be in place before the first sync or pull runs. That
late binding is deliberate — tests patch those two attributes here and expect
the patches to reach the callers.
"""

from __future__ import annotations

from bilibili_podcast.storage._compare import _md5, _top_dir
from bilibili_podcast.storage._metadata import (
    CHAPTERS_CONTENT_TYPE,
    CHAPTERS_KEY_SUFFIX,
    _cache_control,
    _content_type,
    make_s3_client,
)
from bilibili_podcast.storage._pull import PullResult, _download_one, pull
from bilibili_podcast.storage._sync import SyncResult, sync

__all__ = [
    "CHAPTERS_CONTENT_TYPE",
    "CHAPTERS_KEY_SUFFIX",
    "PullResult",
    "SyncResult",
    "_cache_control",
    "_content_type",
    "_download_one",
    "_md5",
    "_top_dir",
    "make_s3_client",
    "pull",
    "sync",
]
