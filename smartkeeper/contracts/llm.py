"""LLM 调用的数据类型和接口。"""

from __future__ import annotations

from typing import Protocol

from pydantic import JsonValue

from smartkeeper.contracts.base import Frozen


class SearchRecord(Frozen):
    query: str
    urls: tuple[str, ...] = ()


class LLMResult(Frozen):
    text: str
    model: str
    input_tokens: int = 0  # 全部输入（含命中缓存的）
    output_tokens: int = 0
    cached_input_tokens: int = 0  # 输入里命中提示缓存的部分（按缓存价计费）
    searches: tuple[SearchRecord, ...] = ()
    stop_reason: str | None = None
    duration_ms: int = 0
    call_id: int | None = None  # llm_call 记录的 id


class LLMError(Exception):
    """调用失败（网络、鉴权、拒答等），不含校验失败。"""

    def __init__(self, code: str, detail: str = "") -> None:
        self.code = code
        self.detail = detail
        super().__init__(f"{code}: {detail}")


type Message = dict[str, JsonValue]


class LLMClient(Protocol):
    supports_search: bool

    def complete(
        self,
        *,
        purpose: str,
        model: str,
        system: str,
        messages: list[Message],
        json_schema: dict[str, JsonValue] | None = None,
        allow_search: bool = False,
        game_id: str | None = None,
        max_tokens: int | None = None,
        quick: bool = False,
    ) -> LLMResult:
        """一次调用。json_schema 只作为提示写进请求，结果一律由调用方在本地校验。max_tokens：这次的输出上限
        （含思考；None 用客户端自己的）。quick：直接作答，不先思考（服务商有开关时关掉思考，能设温度的用低温度）：
        对着清单读的小请求，思考只会把上限用光。"""
        ...


class LLMCallRecord(Frozen):
    id: int
    game_id: str | None
    purpose: str
    provider: str
    model: str
    system: str
    messages: list[Message]
    response: str
    searches: tuple[SearchRecord, ...]
    input_tokens: int
    output_tokens: int
    cached_input_tokens: int
    duration_ms: int
    valid: bool | None
    error: str | None
    created_at: str


class LLMProfile(Frozen):
    """一套模型选择（管理员在控制台里建，开局时选）。judge 用于开场、检定规划、回合裁定，
    writer 用于其余调用。provider 是服务器上配好了密钥的实现（anthropic、openai、openai_compat）。"""

    id: str
    name: str
    judge_provider: str
    judge_model: str
    writer_provider: str
    writer_model: str


class LLMCallLog(Protocol):
    def mark(self, call_id: int, valid: bool) -> None: ...

    def list(self, game_id: str | None = None, limit: int = 200) -> list[LLMCallRecord]: ...
