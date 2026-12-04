"""存储抽象层的公共小类型：异常与 ``stat`` 替身。"""

from __future__ import annotations


class StoreError(RuntimeError):
    """存储后端不可用或配置缺失。"""


class Stat:
    """``os.stat_result`` 的最小替身；业务代码只用 ``st_size``。"""

    __slots__ = ("st_size",)

    def __init__(self, st_size: int) -> None:
        self.st_size = int(st_size)

    def __repr__(self) -> str:  # pragma: no cover - 调试用
        return f"Stat(st_size={self.st_size})"
