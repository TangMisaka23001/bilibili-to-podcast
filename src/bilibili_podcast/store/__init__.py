"""存储抽象层：把「产物放在哪」从业务逻辑里剥离出来。

设计要点
--------
业务代码只依赖两个协议：

``StorePath``
    路径句柄。本地后端直接返回 ``pathlib.Path``（本地模式行为与改造前逐字节
    一致），对象存储后端返回 ``S3Path``。两者支持同一套操作：``/``、``name``、
    ``parent``、``suffix``、``stem``、``exists()``、``is_file()``、``is_dir()``、
    ``stat().st_size``、``read_text()``、``write_text()``、``read_bytes()``、
    ``write_bytes()``、``touch()``、``mkdir()``、``iterdir()``、``glob()``、
    ``unlink()``、``with_suffix()``。

``Store``
    后端能力。负责根路径、本地工作目录（yt-dlp / ffmpeg 必须拿到真实本地
    文件，所以下载与转码永远在本地临时目录完成，处理完再上传回对象存储），
    以及按前缀删除。

不变式：产物在对象存储里的 key == 相对 ``output`` 根目录的路径；
公开 URL == ``RSS_URL_PREFIX`` + 相对路径。

根路径即后端
------------
所有对外入口（``rss.generate``、``cli.fetch`` 等）接受 ``str | Path |
S3Path``：

- 传 ``str`` / ``Path`` → 本地后端，语义与改造前完全一致（现有测试零改动）。
- 传 ``S3Path`` → 对象存储后端。

CLI 用 :func:`resolve_root` 构造根句柄，后端由 ``storage.backend`` 配置项
（或 ``B2P_STORAGE_BACKEND`` 环境变量、``--backend`` 参数）决定。

模块划分
--------
本包按职责拆成四个子模块，本模块只做门面导出与后端选择：

``_types``
    ``StoreError`` 与 ``Stat``。
``paths``
    ``StorePath`` 协议与 ``S3Path``。
``backends``
    ``Stage``、``Store`` 抽象基类、``LocalStore``。
``s3``
    ``S3Store``。
"""

from __future__ import annotations

import os
import shutil
from pathlib import Path
from typing import Any

from bilibili_podcast.logger import get_logger
from bilibili_podcast.storage import make_s3_client
from bilibili_podcast.store._types import Stat, StoreError
from bilibili_podcast.store.backends import LocalStore, Stage, Store
from bilibili_podcast.store.paths import S3Path, StorePath
from bilibili_podcast.store.s3 import S3Store

logger = get_logger(__name__)

_LOCAL_BACKENDS = ("local", "file", "fs", "disk")
_REMOTE_BACKENDS = ("s3", "r2", "object", "objectstorage")


def is_remote(path: Any) -> bool:
    """该路径句柄是否位于对象存储。"""
    return isinstance(path, S3Path)


def as_local_path(path: Any) -> Path:
    """把本地后端的路径句柄还原成真实 ``pathlib.Path``。

    ``StorePath`` 是 ``S3Path`` 的基类，``isinstance`` 判否并不能让 mypy 把
    ``Path | StorePath`` 收窄成 ``Path``，所以需要一个显式的转换入口。
    对象存储后端没有本地路径，直接抛 ``TypeError``——调用方都先判过
    ``is_remote``，抛错只会在后端接入出错时暴露。
    """
    if isinstance(path, S3Path):
        raise TypeError(f"not a local path: {path!r}")
    return Path(path)


def children_of(target: Any) -> list[Path | StorePath]:
    """列出目录下的直接子项，两种后端统一返回 ``list``。

    ``pathlib.Path.iterdir()`` 是生成器、``StorePath.iterdir()`` 返回 list，
    两者做 union 时 mypy 只能推成 ``object``，调用方随之丢失 ``name`` /
    ``is_dir`` 的类型信息。统一成 list 后类型即 ``Path | StorePath``，
    也便于直接 ``sorted()``。
    """
    return list(target.iterdir())


def as_root(value: Any) -> Any:
    """把字符串根路径转成 ``Path``；``Path`` / ``S3Path`` 原样返回。

    对外入口统一接受 ``str | Path | S3Path``：``str`` 一律按本地目录处理，
    这样既有调用方（传 ``"output"``）行为不变。
    """
    if isinstance(value, str):
        return Path(value)
    return value


def remove_tree(target: Any) -> None:
    """删除一个「目录」（本地递归删，远端按前缀删）。"""
    if isinstance(target, S3Path):
        target.store.delete_prefix(target.key)
        return
    shutil.rmtree(target)


def stage_for(target: Any) -> Stage:
    """为目标路径准备工作目录（本地 → 就是该目录；远端 → 临时目录）。"""
    if isinstance(target, S3Path):
        return target.store.stage(target)
    path = Path(target)
    path.mkdir(parents=True, exist_ok=True)
    return Stage(LocalStore(path), path, path, cleanup=False)


def resolve_backend(config: dict | None, backend: str | None = None) -> str:
    """决定使用哪个后端：显式参数 > 环境变量 > 配置 > local。"""
    if backend:
        return backend.strip().lower()
    env = os.environ.get("B2P_STORAGE_BACKEND")
    if env:
        return env.strip().lower()
    storage_cfg = (config or {}).get("storage") or {}
    chosen = storage_cfg.get("backend") or "local"
    return str(chosen).strip().lower()


def build_store(
    config: dict | None,
    *,
    backend: str | None = None,
    local_root: Path | str = "output",
) -> Store:
    """按配置构造存储后端。"""
    config = config or {}
    chosen = resolve_backend(config, backend)
    if chosen in _LOCAL_BACKENDS:
        return LocalStore(Path(local_root))
    if chosen in _REMOTE_BACKENDS:
        r2 = config.get("R2") or {}
        missing = [
            key
            for key in ("ACCESS_KEY", "SECRET_KEY", "ENDPOINT_URL", "BUCKET_NAME")
            if not r2.get(key)
        ]
        if missing:
            raise StoreError(f"R2 配置缺失: {', '.join(missing)}")
        # 必须经由本模块属性查找 ``make_s3_client``：测试用
        # ``monkeypatch.setattr(store_mod, "make_s3_client", ...)`` 替换它。
        client = make_s3_client(r2["ACCESS_KEY"], r2["SECRET_KEY"], r2["ENDPOINT_URL"])
        prefix = str((config.get("storage") or {}).get("prefix") or "")
        return S3Store(r2["BUCKET_NAME"], client, prefix)
    raise StoreError(f"未知的存储后端: {chosen}")


def resolve_root(
    config: dict | None,
    output_root: Path | str = "output",
    backend: str | None = None,
) -> Any:
    """构造根路径句柄：本地返回 ``Path``，对象存储返回 ``S3Path``。"""
    chosen = resolve_backend(config, backend)
    if chosen in _REMOTE_BACKENDS:
        return build_store(config, backend=chosen, local_root=output_root).root()
    return Path(output_root)


def store_of(root: Any, config: dict | None = None) -> Store:
    """拿到与根句柄对应的后端。

    ``S3Path`` 自带后端；``str`` / ``Path`` 则按配置里的 backend 决定
    （默认本地），这样 ``store_of(root)`` 与 ``resolve_root(root)`` 的语义
    保持一致。
    """
    if isinstance(root, S3Path):
        return root.store
    if isinstance(root, (Path, str)):
        backend = resolve_backend(config)
        if backend in _REMOTE_BACKENDS:
            return build_store(config, backend=backend, local_root=root)
        return LocalStore(Path(root))
    raise StoreError(f"无法识别的根目录: {root!r}")


__all__ = [
    "LocalStore",
    "S3Path",
    "S3Store",
    "Stage",
    "Stat",
    "Store",
    "StoreError",
    "StorePath",
    "as_local_path",
    "as_root",
    "build_store",
    "children_of",
    "is_remote",
    "remove_tree",
    "resolve_backend",
    "resolve_root",
    "stage_for",
    "store_of",
]
