"""路径句柄：``StorePath`` 协议与远端实现 ``S3Path``。

业务代码只依赖 ``StorePath`` 这套接口：本地后端直接返回 ``pathlib.Path``
（它天然满足全部方法），远端返回 ``S3Path``，因此同一套代码可在两种后端
上运行。
"""
from __future__ import annotations

from typing import Any

from bilibili_podcast.store._types import Stat


class StorePath:
    """远端路径句柄的公共接口。

    本地后端不使用这个类，直接返回 ``pathlib.Path``——它天然满足这里列出的
    全部方法。业务代码只使用本接口，因此同一套代码可在两种后端上运行。
    """

    @property
    def name(self) -> str:
        raise NotImplementedError

    @property
    def suffix(self) -> str:
        raise NotImplementedError

    @property
    def stem(self) -> str:
        raise NotImplementedError

    @property
    def parent(self) -> "StorePath":
        raise NotImplementedError

    def __truediv__(self, other: str) -> "StorePath":
        raise NotImplementedError

    # 业务代码会对 ``iterdir()`` 的结果排序（按 key / 文件名），本地
    # ``pathlib.Path`` 天然可比较，这里把比较协议显式声明出来。
    def __lt__(self, other: Any) -> bool:
        raise NotImplementedError

    def __eq__(self, other: object) -> bool:
        raise NotImplementedError

    def __hash__(self) -> int:
        raise NotImplementedError

    def exists(self) -> bool:
        raise NotImplementedError

    def is_file(self) -> bool:
        raise NotImplementedError

    def is_dir(self) -> bool:
        raise NotImplementedError

    def stat(self) -> Stat:
        raise NotImplementedError

    def read_text(self, encoding: str = "utf-8") -> str:
        raise NotImplementedError

    def read_bytes(self) -> bytes:
        raise NotImplementedError

    def write_text(self, data: str, encoding: str = "utf-8") -> int:
        raise NotImplementedError

    def write_bytes(self, data: bytes) -> int:
        raise NotImplementedError

    def touch(self) -> None:
        raise NotImplementedError

    def mkdir(self, parents: bool = False, exist_ok: bool = False) -> None:
        raise NotImplementedError

    def iterdir(self) -> list["StorePath"]:
        raise NotImplementedError

    def glob(self, pattern: str) -> list["StorePath"]:
        raise NotImplementedError

    def unlink(self, missing_ok: bool = False) -> None:
        raise NotImplementedError

    def with_suffix(self, suffix: str) -> "StorePath":
        raise NotImplementedError


class S3Path(StorePath):
    """对象存储里的某个 key。"""

    __slots__ = ("store", "key", "_is_dir")

    # ``store`` 实际是 ``S3Store``；此处标 ``Any`` 是为了避免 paths ↔ s3
    # 互相导入（``s3`` 模块需要 ``S3Path``，反之亦然）。
    def __init__(self, store: Any, key: str, is_dir: bool | None = None) -> None:
        self.store = store
        self.key = key.strip("/")
        self._is_dir = is_dir

    # -- 路径语义 -------------------------------------------------------
    @property
    def name(self) -> str:
        return self.key.rsplit("/", 1)[-1] if "/" in self.key else self.key

    @property
    def parent(self) -> "S3Path":
        if "/" not in self.key:
            return S3Path(self.store, "", is_dir=True)
        return S3Path(self.store, self.key.rsplit("/", 1)[0], is_dir=True)

    @property
    def suffix(self) -> str:
        name = self.name
        dot = name.rfind(".")
        return name[dot:] if dot > 0 else ""

    @property
    def stem(self) -> str:
        name = self.name
        suffix = self.suffix
        return name[: -len(suffix)] if suffix else name

    def __truediv__(self, other: str) -> "S3Path":
        other = str(other)
        key = f"{self.key}/{other}" if self.key else other
        return S3Path(self.store, key)

    def __str__(self) -> str:
        return self.key

    def __repr__(self) -> str:  # pragma: no cover - 调试用
        return f"S3Path({self.key!r})"

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, S3Path):
            return NotImplemented
        return self.key == other.key and self.store is other.store

    def __hash__(self) -> int:
        return hash((id(self.store), self.key))

    def __lt__(self, other: Any) -> bool:
        if isinstance(other, S3Path):
            return self.key < other.key
        return NotImplemented

    # -- 读写 -----------------------------------------------------------
    def exists(self) -> bool:
        if self.store.object_size(self.key) is not None:
            return True
        return self.store.has_children(self.key)

    def is_file(self) -> bool:
        # ``_is_dir`` 表示「已知是目录」：True=目录，False=文件，None=未知。
        if self._is_dir is True:
            return False
        return self.store.object_size(self.key) is not None

    def is_dir(self) -> bool:
        if self._is_dir is True:
            return True
        if self._is_dir is False:
            return False
        return self.store.has_children(self.key)

    def stat(self) -> Stat:
        size = self.store.object_size(self.key)
        if size is None:
            raise FileNotFoundError(self.key)
        return Stat(size)

    def read_text(self, encoding: str = "utf-8") -> str:
        return self.store.get_bytes(self.key).decode(encoding)

    def read_bytes(self) -> bytes:
        return self.store.get_bytes(self.key)

    def write_text(self, data: str, encoding: str = "utf-8") -> int:
        payload = data.encode(encoding)
        self.store.put_bytes(self.key, payload)
        return len(payload)

    def write_bytes(self, data: bytes) -> int:
        self.store.put_bytes(self.key, data)
        return len(data)

    def touch(self) -> None:
        self.store.put_bytes(self.key, b"")

    def mkdir(self, parents: bool = False, exist_ok: bool = False) -> None:
        # 对象存储没有目录概念；空操作即可，保持接口一致。
        return None

    # 返回类型与 ``StorePath`` 协议保持一致（``list`` 是不可变的协变位置，
    # 声明成 ``list[S3Path]`` 会因不变性而无法覆盖基类）。
    def iterdir(self) -> list[StorePath]:
        return list(self.store.children(self.key))

    def glob(self, pattern: str) -> list[StorePath]:
        return list(self.store.glob(self.key, pattern))

    def unlink(self, missing_ok: bool = False) -> None:
        if self.store.object_size(self.key) is None:
            if missing_ok:
                return
            raise FileNotFoundError(self.key)
        self.store.delete(self.key)

    def with_suffix(self, suffix: str) -> "S3Path":
        name = self.name
        dot = name.rfind(".")
        base = name[:dot] if dot > 0 else name
        return self.parent / f"{base}{suffix}"
