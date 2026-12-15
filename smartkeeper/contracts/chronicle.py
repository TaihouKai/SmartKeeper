"""故事账本的接口：发生过的事、因果、谁知道什么、将要发生的后果。

账本是一组条目（JSON 对象），事实来源是事件日志；内核不存任何东西，每次调用都由条目归并出状态再回答。
条目和答案的形状由叙事内核规定（见 `smartkeeper/chronicle/README.md`），这里只当作 JSON 传递。
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Protocol

from pydantic import JsonValue

from smartkeeper.contracts.base import JsonDict

__all__ = ["Chronicle", "ChronicleError", "LedgerEntry"]

type LedgerEntry = JsonDict


class ChronicleError(Exception):
    """账本拒绝了输入（不认识的实体、类型不对的值……）。message 说明是哪一条、哪个参数。"""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        self.message = message
        super().__init__(f"{code}: {message}")


class Chronicle(Protocol):
    api_version: str

    def call(
        self, op: str, world: JsonDict, entries: Sequence[LedgerEntry], args: Sequence[JsonValue]
    ) -> JsonValue:
        """op：`query.<名字>`、`read.prepare`、`read.accept`、`foresee.prepare`、`foresee.accept`、`deliberate.*`、`touch.*`。
        world 是世界定义（实体、谓词），entries 是账本条目；args 是状态之后的那些参数。"""
        ...
