from __future__ import annotations

from types import SimpleNamespace
from typing import Any, cast

import pytest
import sqlalchemy as sa

from smartkeeper.contracts import LLMError
from smartkeeper.llm import AnthropicLLM, FakeLLM, RecordingLLM, SqlLLMCallLog


class _Stream:
    def __init__(self, msg: Any) -> None:
        self.msg = msg

    def __enter__(self) -> _Stream:
        return self

    def __exit__(self, *a: object) -> None:
        return None

    def get_final_message(self) -> Any:
        return self.msg


class StubAnthropic:
    """模仿 SDK 的 client.beta.messages.stream(...)，按顺序返回预置的消息。"""

    def __init__(self, messages: list[Any]) -> None:
        self.sent: list[dict[str, Any]] = []
        outer = self

        class _Messages:
            def stream(self, **kw: Any) -> _Stream:
                outer.sent.append(kw)
                return _Stream(messages.pop(0))

        self.beta = SimpleNamespace(messages=_Messages())


def msg(content: list[Any], stop: str = "end_turn") -> Any:
    return SimpleNamespace(
        content=content,
        stop_reason=stop,
        model="claude-opus-5-5",
        usage=SimpleNamespace(input_tokens=10, output_tokens=5),
    )


def test_anthropic_text_search_and_pause_turn() -> None:
    first = msg(
        [
            SimpleNamespace(type="server_tool_use", id="s1", input={"query": "setting wiki"}),
            SimpleNamespace(
                type="web_search_tool_result",
                tool_use_id="s1",
                content=[SimpleNamespace(url="https://example.org/a")],
            ),
            SimpleNamespace(type="text", text="part one "),
        ],
        stop="pause_turn",
    )
    second = msg([SimpleNamespace(type="text", text="part two")])
    stub = StubAnthropic([first, second])
    llm = AnthropicLLM(stub, max_tokens=1000)  # type: ignore[arg-type]
    res = llm.complete(
        purpose="x",
        model="claude-opus-5-5",
        system="sys",
        messages=[{"role": "user", "content": "hi"}],
        allow_search=True,
    )
    assert res.text == "part one part two"
    assert res.searches[0].query == "setting wiki"
    assert res.searches[0].urls == ("https://example.org/a",)
    assert (res.input_tokens, res.output_tokens) == (20, 10)
    assert stub.sent[0]["tools"][0]["type"] == "web_search_20260209"
    assert stub.sent[0]["fallbacks"] == "default"
    assert len(stub.sent[1]["messages"]) == 2  # 暂停的那一段被接回去继续


def test_anthropic_no_search_tool_when_disallowed_and_refusal() -> None:
    stub = StubAnthropic([msg([], stop="refusal")])
    llm = AnthropicLLM(stub)  # type: ignore[arg-type]
    with pytest.raises(LLMError):
        llm.complete(
            purpose="x", model="m", system="s", messages=[{"role": "user", "content": "x"}]
        )
    assert "tools" not in stub.sent[0]


def test_recording_writes_llm_call() -> None:
    log = SqlLLMCallLog(sa.create_engine("sqlite://"))
    fake = FakeLLM()
    fake.push("chat", "hello")
    rec = RecordingLLM(fake, log)
    res = rec.complete(
        purpose="chat",
        model="m",
        system="S",
        messages=[{"role": "user", "content": "q"}],
        game_id="g1",
    )
    assert res.call_id is not None
    log.mark(res.call_id, True)
    (row,) = log.list("g1")
    assert (row.purpose, row.response, row.valid, row.system) == ("chat", "hello", True, "S")
    with pytest.raises(LLMError):
        rec.complete(purpose="nothing", model="m", system="S", messages=[], game_id="g1")
    assert log.list("g1")[0].error is not None


def test_fake_never_searches() -> None:
    fake = FakeLLM()
    assert fake.supports_search is False


class StubOpenAI:
    """模仿 SDK 的 client.responses.create(...)。"""

    def __init__(self, resp: Any) -> None:
        self.sent: list[dict[str, Any]] = []
        outer = self

        class _Responses:
            def create(self, **kw: Any) -> Any:
                outer.sent.append(kw)
                return resp

        self.responses = _Responses()


def oa_resp(
    text: str, output: list[Any], status: str = "completed", reason: str | None = None
) -> Any:
    return SimpleNamespace(
        output=output,
        output_text=text,
        status=status,
        incomplete_details=SimpleNamespace(reason=reason) if reason else None,
        model="gpt-x",
        usage=SimpleNamespace(input_tokens=7, output_tokens=3),
    )


def test_openai_responses_search_records_and_tool_only_when_allowed() -> None:
    from smartkeeper.llm import OpenAIResponsesLLM

    call = SimpleNamespace(
        type="web_search_call",
        action=SimpleNamespace(
            type="search", query="rule lookup", sources=[SimpleNamespace(url="https://a")]
        ),
    )
    stub = StubOpenAI(oa_resp("hello", [call]))
    llm = OpenAIResponsesLLM(client=stub, search=True)  # type: ignore[arg-type]
    res = llm.complete(
        purpose="chat",
        model="gpt-x",
        system="sys",
        messages=[{"role": "user", "content": "hi"}],
        allow_search=True,
    )
    assert res.text == "hello" and res.input_tokens == 7
    assert [(s.query, s.urls) for s in res.searches] == [("rule lookup", ("https://a",))]
    assert stub.sent[0]["tools"] == [{"type": "web_search"}]
    assert stub.sent[0]["instructions"] == "sys"
    llm.complete(purpose="feedback", model="gpt-x", system="s", messages=[], allow_search=False)
    assert "tools" not in stub.sent[1]


def test_openai_responses_incomplete_without_text_is_an_error() -> None:
    from smartkeeper.llm import OpenAIResponsesLLM

    stub = StubOpenAI(oa_resp("", [], status="incomplete", reason="max_output_tokens"))
    llm = OpenAIResponsesLLM(client=stub)  # type: ignore[arg-type]
    with pytest.raises(LLMError):
        llm.complete(purpose="x", model="gpt-x", system="s", messages=[])


def test_openai_responses_cache_key_per_game_and_cached_tokens_recorded() -> None:
    from smartkeeper.llm import OpenAIResponsesLLM

    resp = oa_resp("ok", [])
    resp.usage = SimpleNamespace(
        input_tokens=100, output_tokens=3, input_tokens_details=SimpleNamespace(cached_tokens=80)
    )
    stub = StubOpenAI(resp)
    log = SqlLLMCallLog(sa.create_engine("sqlite://"))
    rec = RecordingLLM(OpenAIResponsesLLM(client=stub), log)  # type: ignore[arg-type]
    res = rec.complete(purpose="plan", model="gpt-x", system="s", messages=[], game_id="g1")
    # 同一局的调用落在同一份提示缓存上
    assert stub.sent[0]["prompt_cache_key"] == "smartkeeper-g1"
    assert (res.input_tokens, res.cached_input_tokens) == (100, 80)
    assert log.list("g1")[0].cached_input_tokens == 80
    rec.complete(purpose="copilot", model="gpt-x", system="s", messages=[])
    assert "prompt_cache_key" not in stub.sent[1]


def test_openai_responses_quick_uses_the_lowest_effort_the_model_takes() -> None:
    import httpx
    import openai

    from smartkeeper.llm import OpenAIResponsesLLM

    sent: list[dict[str, Any]] = []

    class _Responses:
        def create(self, **kw: Any) -> Any:
            sent.append(kw)
            if kw.get("reasoning") == {"effort": "none"}:
                req = httpx.Request("POST", "https://x/v1/responses")
                raise openai.BadRequestError(
                    "Unsupported value: 'reasoning.effort' does not support 'none'",
                    response=cast(Any, httpx.Response(400, request=req)),
                    body=None,
                )
            return oa_resp("ok", [])

    stub = SimpleNamespace(responses=_Responses())
    llm = OpenAIResponsesLLM(client=stub)  # type: ignore[arg-type]
    llm.complete(purpose="setting_touch", model="m", system="s", messages=[], quick=True)
    assert [k.get("reasoning") for k in sent] == [{"effort": "none"}, {"effort": "minimal"}]
    llm.complete(purpose="setting_touch", model="m", system="s", messages=[], quick=True)
    assert sent[-1]["reasoning"] == {"effort": "minimal"}  # 试出来的记住
    llm.complete(purpose="plan", model="m", system="s", messages=[])
    assert "reasoning" not in sent[-1]  # 别的请求照旧


def test_openai_compat_quick_turns_thinking_off() -> None:
    import openai

    from smartkeeper.llm import OpenAICompatLLM

    sent: list[dict[str, Any]] = []
    choice = SimpleNamespace(finish_reason="stop", message=SimpleNamespace(content="{}"))
    resp = SimpleNamespace(choices=[choice], model="m", usage=None)

    class _Completions:
        def create(self, **kw: Any) -> Any:
            sent.append(kw)
            return resp

    llm = OpenAICompatLLM(base_url="https://x", api_key="k")
    llm._client = SimpleNamespace(chat=SimpleNamespace(completions=_Completions()))  # type: ignore[assignment]
    llm.complete(purpose="setting_touch", model="m", system="s", messages=[], quick=True)
    assert sent[0]["extra_body"] == {"thinking": {"type": "disabled"}}
    assert sent[0]["temperature"] == 0
    llm.complete(purpose="plan", model="m", system="s", messages=[])
    assert sent[1]["extra_body"] is None and sent[1]["temperature"] is openai.omit
