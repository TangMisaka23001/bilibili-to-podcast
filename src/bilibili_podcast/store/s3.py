"""对象存储后端 ``S3Store``（S3 / R2）。"""
from __future__ import annotations

import tempfile
from pathlib import Path
from typing import Any

from bilibili_podcast.store._helpers import (
    _cache_control_for,
    _content_type_for,
    _glob_match,
    _is_missing,
)
from bilibili_podcast.store.backends import Stage, Store
from bilibili_podcast.store.paths import S3Path


class S3Store(Store):
    """对象存储后端（S3 / R2）。"""

    def __init__(self, bucket: str, client: Any, prefix: str = "") -> None:
        self.bucket = bucket
        self.client = client
        self.prefix = prefix.strip("/")
        self._sizes: dict[str, int] = {}
        self._missing: set[str] = set()
        self._listings: dict[str, dict[str, int]] = {}

    # -- key 映射 -------------------------------------------------------
    def _abs_key(self, key: str) -> str:
        key = key.strip("/")
        if not self.prefix:
            return key
        return f"{self.prefix}/{key}" if key else self.prefix

    def _rel_key(self, abs_key: str) -> str:
        if not self.prefix:
            return abs_key
        if abs_key == self.prefix:
            return ""
        if abs_key.startswith(self.prefix + "/"):
            return abs_key[len(self.prefix) + 1 :]
        return abs_key

    # -- 元数据 ---------------------------------------------------------
    def object_size(self, key: str) -> int | None:
        """返回对象字节数；不存在返回 None。"""
        key = key.strip("/")
        if not key:
            # 桶根不是对象，head_object 会因为 Key 为空而报参数错误。
            return None
        if key in self._sizes:
            return self._sizes[key]
        if key in self._missing:
            return None
        try:
            head = self.client.head_object(Bucket=self.bucket, Key=self._abs_key(key))
        except Exception as exc:
            if _is_missing(exc):
                self._missing.add(key)
                return None
            raise
        size = int(head["ContentLength"])
        self._sizes[key] = size
        return size

    def has_children(self, key: str) -> bool:
        """前缀下是否还有对象（即是不是一个「目录」）。"""
        return bool(self.list_objects(key))

    def list_objects(self, prefix: str = "") -> dict[str, int]:
        """列出前缀下的全部对象：key（相对 store prefix）-> size。

        返回的 key 与 :meth:`object_size` 的 key 空间一致（即相对 store
        prefix，而非相对查询前缀），这样删除与列举都能直接复用同一套
        key 映射，不必再做一次前缀换算。
        """
        prefix = prefix.strip("/")
        cached = self._listings.get(prefix)
        if cached is not None:
            return cached
        if prefix:
            abs_prefix = self._abs_key(prefix) + "/"
        else:
            abs_prefix = (self._abs_key("") + "/") if self.prefix else ""
        found: dict[str, int] = {}
        token: str | None = None
        while True:
            kwargs: dict[str, Any] = {"Bucket": self.bucket, "Prefix": abs_prefix}
            if token:
                kwargs["ContinuationToken"] = token
            resp = self.client.list_objects_v2(**kwargs)
            for item in resp.get("Contents", []):
                rel = self._rel_key(item["Key"])
                size = int(item["Size"])
                found[rel] = size
                self._sizes[rel] = size
                self._missing.discard(rel)
            if not resp.get("IsTruncated"):
                break
            token = resp.get("NextContinuationToken")
        self._listings[prefix] = found
        return found

    def children(self, prefix: str = "") -> list[S3Path]:
        """列出直接子项（文件与「目录」），按 key 排序。"""
        prefix = prefix.strip("/")
        objects = self.list_objects(prefix)
        base = f"{prefix}/" if prefix else ""
        files: set[str] = set()
        dirs: set[str] = set()
        for key in objects:
            if base and not key.startswith(base):
                continue
            rest = key[len(base) :]
            if not rest:
                continue
            if "/" in rest:
                dirs.add(rest.split("/", 1)[0])
            else:
                files.add(rest)
        out = [S3Path(self, f"{base}{name}", is_dir=False) for name in sorted(files)]
        out.extend(S3Path(self, f"{base}{name}", is_dir=True) for name in sorted(dirs))
        return out

    def glob(self, prefix: str, pattern: str) -> list[S3Path]:
        """按 ``pathlib`` 语义匹配前缀下的相对路径。

        ``*`` 不跨目录分隔符，因此 ``*/*`` 恰好匹配两级路径——这与
        ``Path.glob("*/*")`` 一致（``fnmatch`` 不具备该语义，故不复用）。
        """
        prefix = prefix.strip("/")
        base = f"{prefix}/" if prefix else ""
        objects = self.list_objects(prefix)
        pat_parts = [part for part in pattern.split("/") if part]
        files: set[str] = set()
        dirs: set[str] = set()
        for key in objects:
            if base and not key.startswith(base):
                continue
            rest = key[len(base) :]
            if not rest:
                continue
            parts = rest.split("/")
            files.add("/".join(parts))
            for i in range(1, len(parts)):
                dirs.add("/".join(parts[:i]))
        matched: list[str] = []
        for rel in files:
            if _glob_match(pat_parts, rel.split("/")):
                matched.append(rel)
        for rel in dirs:
            if _glob_match(pat_parts, rel.split("/")):
                matched.append(rel)
        matched.sort()
        return [
            S3Path(self, f"{base}{rel}", is_dir=(rel in dirs))
            for rel in matched
        ]

    # -- 读写 -----------------------------------------------------------
    def get_bytes(self, key: str) -> bytes:
        key = key.strip("/")
        try:
            obj = self.client.get_object(Bucket=self.bucket, Key=self._abs_key(key))
        except Exception as exc:
            if _is_missing(exc):
                self._missing.add(key)
                raise FileNotFoundError(key) from exc
            raise
        return obj["Body"].read()

    def put_bytes(self, key: str, data: bytes) -> None:
        key = key.strip("/")
        self.client.put_object(
            Bucket=self.bucket,
            Key=self._abs_key(key),
            Body=data,
            ContentType=_content_type_for(key),
            CacheControl=_cache_control_for(key),
        )
        self._sizes[key] = len(data)
        self._missing.discard(key)
        self._invalidate_listings(key)

    def delete(self, key: str) -> None:
        key = key.strip("/")
        self.client.delete_object(Bucket=self.bucket, Key=self._abs_key(key))
        self._sizes.pop(key, None)
        self._missing.add(key)
        self._invalidate_listings(key)

    def delete_prefix(self, prefix: str) -> int:
        """删除前缀下的全部对象，返回删除数量。

        ``prefix`` 既可以是一个「目录前缀」，也可以正好是某个对象的 key
        （后者用于删除单个文件）。两种情况都会一并处理。
        """
        prefix = prefix.strip("/")
        removed = 0
        if self.object_size(prefix) is not None:
            self.client.delete_object(Bucket=self.bucket, Key=self._abs_key(prefix))
            self._sizes.pop(prefix, None)
            self._missing.add(prefix)
            removed += 1
        objects = self.list_objects(prefix)
        base = f"{prefix}/" if prefix else ""
        for key in sorted(objects):
            if base and not key.startswith(base):
                continue
            self.client.delete_object(Bucket=self.bucket, Key=self._abs_key(key))
            self._sizes.pop(key, None)
            self._missing.add(key)
            removed += 1
        self._invalidate_listings(prefix)
        return removed

    def _invalidate_listings(self, key: str) -> None:
        key = key.strip("/")
        for prefix in list(self._listings):
            if key == prefix or key.startswith(f"{prefix}/") or prefix.startswith(f"{key}/"):
                self._listings.pop(prefix, None)

    # -- Store 接口 -----------------------------------------------------
    def root(self) -> S3Path:
        return S3Path(self, "", is_dir=True)

    def stage(self, target: Any) -> Stage:
        tmp = Path(tempfile.mkdtemp(prefix="b2p-stage-"))
        return Stage(self, target, tmp, cleanup=True)

    def put_file(self, target: Any, local_file: Path) -> None:
        key = str(target).strip("/")
        self.client.upload_file(
            str(local_file),
            self.bucket,
            self._abs_key(key),
            ExtraArgs={
                "ContentType": _content_type_for(key),
                "CacheControl": _cache_control_for(key),
            },
        )
        self._sizes.pop(key, None)
        self._missing.discard(key)
        self._invalidate_listings(key)

    def fetch_to(self, target: Any, local_file: Path) -> None:
        key = str(target).strip("/")
        dest = Path(local_file)
        dest.parent.mkdir(parents=True, exist_ok=True)
        obj = self.client.get_object(Bucket=self.bucket, Key=self._abs_key(key))
        body = obj["Body"]
        try:
            with dest.open("wb") as handle:
                for chunk in body.iter_chunks(chunk_size=1 << 20):
                    if chunk:
                        handle.write(chunk)
        finally:
            close = getattr(body, "close", None)
            if callable(close):
                close()
