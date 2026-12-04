"""后端能力：``Stage`` 本地工作目录、``Store`` 抽象基类、``LocalStore``。"""
from __future__ import annotations

import shutil
from abc import ABC, abstractmethod
from pathlib import Path
from typing import Any


class Stage:
    """一次本地工作目录：给 yt-dlp / ffmpeg 用，处理完再写回后端。

    本地后端下 ``path`` 就是真实目录、``put`` 是空操作，行为与改造前一致。
    """

    def __init__(self, store: "Store", target: Any, local_dir: Path, cleanup: bool) -> None:
        self.store = store
        self.target = target
        self._dir = local_dir
        self._cleanup = cleanup

    @property
    def path(self) -> Path:
        """本地工作目录。"""
        return self._dir

    def put(self, local_file: Path) -> None:
        """把本地文件写回目标目录（文件名保持不变）。"""
        self.put_at(Path(local_file).name, local_file)

    def put_at(self, name: str, local_file: Path) -> None:
        """把本地文件写回目标目录下的 ``name``。"""
        self.store.put_file(self.target / name, Path(local_file))

    def fetch(self, name: str, remote: Any) -> Path:
        """把远端对象拉到本地工作目录，返回本地路径。"""
        local = self._dir / name
        self.store.fetch_to(remote, local)
        return local

    def __enter__(self) -> "Stage":
        return self

    def __exit__(self, *exc_info: Any) -> None:
        self.close()

    def close(self) -> None:
        if self._cleanup:
            shutil.rmtree(self._dir, ignore_errors=True)


class Store(ABC):
    """存储后端。"""

    @abstractmethod
    def root(self) -> Any:
        """根路径句柄（本地是 ``Path``，远端是 ``S3Path``）。"""

    @abstractmethod
    def stage(self, target: Any) -> Stage:
        """为目标路径准备工作目录。"""

    @abstractmethod
    def put_file(self, target: Any, local_file: Path) -> None:
        """把本地文件写入目标位置。"""

    @abstractmethod
    def fetch_to(self, target: Any, local_file: Path) -> None:
        """把目标位置的对象拉到本地文件。"""


class LocalStore(Store):
    """本地目录后端；``root()`` 返回真实 ``Path``，语义与改造前完全一致。"""

    def __init__(self, root: Path | str) -> None:
        self._root = Path(root)

    def root(self) -> Path:
        return self._root

    def stage(self, target: Any) -> Stage:
        path = Path(target)
        path.mkdir(parents=True, exist_ok=True)
        return Stage(self, path, path, cleanup=False)

    def put_file(self, target: Any, local_file: Path) -> None:
        local = Path(local_file)
        dest = Path(target)
        if local.resolve() == dest.resolve():
            return
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(local, dest)

    def fetch_to(self, target: Any, local_file: Path) -> None:
        src = Path(target)
        dest = Path(local_file)
        if src.resolve() == dest.resolve():
            return
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, dest)
