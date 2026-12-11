"""统一第三方搜索循环与三协议工具执行（OpenAI / Anthropic / Gemini）。"""

from __future__ import annotations

import asyncio

import pytest

import easy_ai as ea
from conftest import FakeResponse, patch_config, run


@pytest.fixture
def mock_search(monkeypatch):
    """替换 _dispatch_web_search，记录参数并固定返回 2 条结果。"""
    calls = []

    async def fake(args):
        calls.append(args)
        return "SEARCH RESULT", 2

    monkeypatch.setattr(ea, "_dispatch_web_search", fake)
    return calls


def _openai_initial(tool_calls, usage=None):
    data = {"choices": [{"message": {"tool_calls": tool_calls}}]}
    if usage:
        data["usage"] = usage
    return data


def _openai_text(text, usage=None):
    data = {"choices": [{"message": {"content": text}}]}
    if usage:
        data["usage"] = usage
    return data


def _call(call_id="c1", name="web_search", arguments='{"query": "q"}'):
    return {"id": call_id, "type": "function",
            "function": {"name": name, "arguments": arguments}}


def _anthropic_initial(blocks, usage=None):
    data = {"content": blocks}
    if usage:
        data["usage"] = usage
    return data


def _anthropic_text(text, usage=None):
    data = {"content": [{"type": "text", "text": text}]}
    if usage:
        data["usage"] = usage
    return data


def _gemini_initial(parts, usage=None):
    data = {"candidates": [{"content": {"role": "model", "parts": parts}}]}
    if usage:
        data["usageMetadata"] = usage
    return data


def _gemini_text(text, usage=None):
    data = {"candidates": [{"content": {"parts": [{"text": text}]}}]}
    if usage:
        data["usageMetadata"] = usage
    return data


def _run_loop(protocol, session, initial_data, user_content="USER"):
    return run(ea._run_third_search_loop(
        protocol, session, "u", {}, "mid", "SYS", user_content, initial_data
    ))


# ==========================================================================
# OpenAIProtocol
# ==========================================================================
def test_openai_no_tool_calls(fake_session, mock_search):
    session = fake_session([])
    reply = _run_loop(ea.OpenAIProtocol, session, _openai_text("直接回答"))
    assert reply.text == "直接回答" and reply.search == ea.SearchResult(False, 0)
    assert session.requests == [] and mock_search == []

    reply2 = _run_loop(
        ea.OpenAIProtocol, session, {"choices": [{"message": {"content": "x", "tool_calls": None}}]}
    )
    assert reply2.text == "x" and session.requests == []


def test_openai_single_round_and_preserves_reasoning(monkeypatch, fake_session, mock_search):
    patch_config(monkeypatch, max_search_rounds=2)
    initial = {"choices": [{"message": {
        "content": "思考中", "reasoning_content": "推理", "tool_calls": [_call()]}}]}
    session = fake_session([_openai_text("最终答案")])
    reply = _run_loop(ea.OpenAIProtocol, session, initial)
    assert reply.text == "最终答案" and reply.search == ea.SearchResult(True, 2)

    payload = session.requests[0]["json"]
    assert [m["role"] for m in payload["messages"]] == ["system", "user", "assistant", "tool"]
    assert payload["messages"][2]["content"] == "思考中"
    assert payload["messages"][2]["reasoning_content"] == "推理"
    assert payload["messages"][3]["content"] == "SEARCH RESULT"
    assert mock_search == [{"query": "q"}]


def test_openai_multi_round_and_last_round_exhausted(monkeypatch, fake_session, mock_search):
    patch_config(monkeypatch, max_search_rounds=3)
    session = fake_session([_openai_initial([_call("c2")]), _openai_text("done")])
    reply = _run_loop(ea.OpenAIProtocol, session, _openai_initial([_call("c1")]))
    assert reply.search.count == 4 and len(session.requests) == 2

    patch_config(monkeypatch, max_search_rounds=1)
    session = fake_session([_openai_text("done")])
    _run_loop(ea.OpenAIProtocol, session, _openai_initial([_call()]))
    payload = session.requests[0]["json"]
    assert "tools" not in payload
    assert payload["messages"][0]["content"] == "SYS"  # 保护前缀 KV 缓存不改 system
    assert payload["messages"][-1]["role"] == "tool"
    assert payload["messages"][-1]["content"].endswith(ea.SEARCH_EXHAUSTED_SUFFIX)

    # 非标准历史回退：若末尾非 tool 消息则仍回退写到 system
    fallback_payload = ea.OpenAIProtocol.build_followup_payload(
        "mid", "SYS", [{"role": "system", "content": "SYS"}, {"role": "user", "content": "u"}], True
    )
    assert fallback_payload["messages"][0]["content"] == "SYS" + ea.SEARCH_EXHAUSTED_SUFFIX

    # 末轮仍吐 tool_calls → 正文为空串
    session = fake_session([_openai_initial([_call("c9")])])
    reply = _run_loop(ea.OpenAIProtocol, session, _openai_initial([_call()]))
    assert reply.text == "" and reply.search.performed is True


def test_openai_tool_errors_and_invalid_json(monkeypatch, fake_session, mock_search):
    patch_config(monkeypatch, max_search_rounds=1)
    for bad_call, expected in [
        (_call(name="other"), "不支持的工具"),
        (_call(arguments="{not json"), "参数格式错误"),
        (_call(arguments="[1,2]"), "参数格式错误"),
    ]:
        session = fake_session([_openai_text("done")])
        _run_loop(ea.OpenAIProtocol, session, _openai_initial([bad_call]))
        assert expected in session.requests[0]["json"]["messages"][3]["content"]
    assert mock_search == []


@pytest.mark.parametrize(
    "tool_call",
    [
        "not-a-dict",
        {"type": "function", "function": {"name": "web_search", "arguments": "{}"}},
        {"id": "", "type": "function", "function": {"name": "web_search", "arguments": "{}"}},
        {"id": "c", "type": "other", "function": {"name": "web_search", "arguments": "{}"}},
        {"id": "c", "type": "function"},
        {"id": "c", "type": "function", "function": {"arguments": "{}"}},
        {"id": "c", "type": "function", "function": {"name": "web_search", "arguments": {}}},
    ],
)
def test_openai_malformed_tool_call_raises(monkeypatch, fake_session, mock_search, tool_call):
    patch_config(monkeypatch, max_search_rounds=1)
    session = fake_session([_openai_text("done")])
    with pytest.raises(ValueError):
        _run_loop(ea.OpenAIProtocol, session, _openai_initial([tool_call]))
    assert mock_search == [] and session.requests == []


def test_openai_mixed_batch_and_direct_bad_shapes(monkeypatch, fake_session, mock_search):
    patch_config(monkeypatch, max_search_rounds=1)
    batch = [_call("ok"), {"type": "function", "function": {"name": "web_search", "arguments": "{}"}}]
    with pytest.raises(ValueError):
        _run_loop(ea.OpenAIProtocol, fake_session([_openai_text("done")]), _openai_initial(batch))
    assert mock_search == []

    with pytest.raises(ValueError):
        run(ea.OpenAIProtocol.execute_assistant_tool_calls([], "not-a-dict"))
    with pytest.raises(ValueError):
        run(ea.OpenAIProtocol.execute_assistant_tool_calls([], {"tool_calls": "x"}))


def test_openai_followup_non_200_raises(monkeypatch, fake_session, mock_search):
    patch_config(monkeypatch, max_search_rounds=1)
    session = fake_session([FakeResponse(500, text="upstream boom")])
    with pytest.raises(ea.ModelHTTPError, match=r"HTTP 500: upstream boom"):
        _run_loop(ea.OpenAIProtocol, session, _openai_initial([_call()]))


# ==========================================================================
# AnthropicProtocol
# ==========================================================================
def test_anthropic_no_tool_use_and_single_round(monkeypatch, fake_session, mock_search):
    session = fake_session([])
    reply = _run_loop(
        ea.AnthropicProtocol, session, _anthropic_text("直接回答"),
        user_content=[{"type": "text", "text": "USER"}],
    )
    assert reply.text == "直接回答" and reply.search.performed is False

    patch_config(monkeypatch, max_search_rounds=2)
    blocks = [
        {"type": "thinking", "thinking": "t", "signature": "sig"},
        {"type": "tool_use", "id": "tu1", "name": "web_search", "input": {"query": "q"}},
    ]
    session = fake_session([_anthropic_text("最终")])
    reply = _run_loop(
        ea.AnthropicProtocol, session, _anthropic_initial(blocks),
        user_content=[{"type": "text", "text": "USER"}],
    )
    assert reply.text == "最终" and reply.search.count == 2
    payload = session.requests[0]["json"]
    assert payload["system"] == "SYS"
    assert payload["messages"][1]["content"] == blocks
    assert payload["messages"][2]["content"][0] == {
        "type": "tool_result", "tool_use_id": "tu1", "content": "SEARCH RESULT",
    }


def test_anthropic_errors_last_round_and_multi_round(monkeypatch, fake_session, mock_search):
    patch_config(monkeypatch, max_search_rounds=1)
    for bad_block, expected in [
        ({"type": "tool_use", "id": "tu1", "name": "other", "input": {}}, "不支持的工具"),
        ({"type": "tool_use", "id": "tu1", "name": "web_search", "input": "bad"}, "参数格式错误"),
    ]:
        session = fake_session([_anthropic_text("done")])
        _run_loop(ea.AnthropicProtocol, session, _anthropic_initial([bad_block]))
        assert expected in session.requests[0]["json"]["messages"][2]["content"][0]["content"]
    assert mock_search == []

    # 末轮保留 tools 并设置 tool_choice=none，system 保持稳定，在末条 user 尾部追加禁搜说明
    t1 = [{"type": "tool_use", "id": "t", "name": "web_search", "input": {"query": "q"}}]
    session = fake_session([_anthropic_text("done")])
    _run_loop(ea.AnthropicProtocol, session, _anthropic_initial(t1))
    last_payload = session.requests[0]["json"]
    assert last_payload["system"] == "SYS"
    assert "tools" in last_payload
    assert last_payload["tool_choice"] == {"type": "none"}
    assert last_payload["messages"][-1]["content"][-1] == {
        "type": "text", "text": ea.SEARCH_EXHAUSTED_SUFFIX.strip(),
    }

    # 非标准历史回退到 system 追加
    fb = ea.AnthropicProtocol.build_followup_payload("mid", "SYS", [{"role": "assistant", "content": []}], True)
    assert fb["system"] == "SYS" + ea.SEARCH_EXHAUSTED_SUFFIX

    # 多轮累计
    patch_config(monkeypatch, max_search_rounds=3)
    session = fake_session([
        _anthropic_initial([{"type": "tool_use", "id": "t2", "name": "web_search", "input": {"query": "q2"}}]),
        _anthropic_text("done"),
    ])
    assert _run_loop(ea.AnthropicProtocol, session, _anthropic_initial(t1)).search.count == 4

    # 无 tool_use 早退
    messages = []
    assert run(ea.AnthropicProtocol.execute_content_tool_uses(messages, [{"type": "text", "text": "x"}])) == 0
    assert messages == []

    # 缺少有效 id 的 tool_use 抛 ValueError
    with pytest.raises(ValueError, match="缺少有效的 id"):
        run(ea.AnthropicProtocol.execute_content_tool_uses(
            [], [{"type": "tool_use", "name": "web_search", "input": {"query": "q"}}]
        ))


# ==========================================================================
# GeminiProtocol
# ==========================================================================
def test_gemini_no_call_and_preserves_thought_signature_and_id(monkeypatch, fake_session, mock_search):
    session = fake_session([])
    reply = _run_loop(
        ea.GeminiProtocol, session, _gemini_text("直接回答"),
        user_content=[{"text": "USER"}],
    )
    assert reply.text == "直接回答" and reply.search.performed is False

    patch_config(monkeypatch, max_search_rounds=2)
    parts = [
        {"thought": True, "text": "hmm", "thoughtSignature": "SIG"},
        {"functionCall": {"name": "web_search", "args": {"query": "q"}, "id": "call_1"}},
    ]
    session = fake_session([_gemini_text("最终")])
    reply = _run_loop(
        ea.GeminiProtocol, session, _gemini_initial(parts),
        user_content=[{"text": "USER"}],
    )
    assert reply.text == "最终" and reply.search.count == 2
    contents = session.requests[0]["json"]["contents"]
    assert contents[1]["parts"] == parts
    assert contents[2]["parts"][0]["functionResponse"] == {
        "name": "web_search", "response": {"result": "SEARCH RESULT"}, "id": "call_1",
    }


def test_gemini_errors_missing_id_last_round_and_multi_round(monkeypatch, fake_session, mock_search):
    patch_config(monkeypatch, max_search_rounds=1)
    for bad_part, expected in [
        ({"functionCall": {"name": "other", "args": {}}}, "不支持的工具"),
        ({"functionCall": {"name": "web_search", "args": "bad"}}, "参数格式错误"),
    ]:
        session = fake_session([_gemini_text("done")])
        _run_loop(ea.GeminiProtocol, session, _gemini_initial([bad_part]))
        fn = session.requests[0]["json"]["contents"][2]["parts"][0]["functionResponse"]
        assert expected in fn["response"]["error"]
    assert mock_search == []

    # 无 call_id 时不写 id；末轮保留 tools + functionCallingConfig.mode=NONE 并在末条 user parts 尾部追加说明
    p1 = [{"functionCall": {"name": "web_search", "args": {"query": "q"}}}]
    session = fake_session([_gemini_text("done")])
    _run_loop(ea.GeminiProtocol, session, _gemini_initial(p1))
    payload = session.requests[0]["json"]
    assert "id" not in payload["contents"][2]["parts"][0]["functionResponse"]
    assert payload["systemInstruction"]["parts"][0]["text"] == "SYS"
    assert "tools" in payload
    assert payload["toolConfig"] == {"functionCallingConfig": {"mode": "NONE"}}
    assert payload["contents"][-1]["parts"][-1] == {"text": ea.SEARCH_EXHAUSTED_SUFFIX.strip()}

    # 非标准历史回退到 systemInstruction 追加
    fb = ea.GeminiProtocol.build_followup_payload("mid", "SYS", [{"role": "model", "parts": []}], True)
    assert fb["systemInstruction"]["parts"][0]["text"] == "SYS" + ea.SEARCH_EXHAUSTED_SUFFIX

    # 多轮累计
    patch_config(monkeypatch, max_search_rounds=3)
    session = fake_session([
        _gemini_initial([{"functionCall": {"name": "web_search", "args": {"query": "q2"}, "id": "c2"}}]),
        _gemini_text("done"),
    ])
    assert _run_loop(ea.GeminiProtocol, session, _gemini_initial(p1)).search.count == 4

    # 早退分支
    assert run(ea.GeminiProtocol.execute_content_function_calls([], {"parts": [{"text": "x"}]})) == 0
    assert run(ea.GeminiProtocol.execute_content_function_calls([], {"parts": "bad"})) == 0
    assert run(ea.GeminiProtocol.execute_content_function_calls([], "bad")) == 0


# ==========================================================================
# 多轮 Token 累计 & 同轮并发搜索
# ==========================================================================
def test_third_search_accumulates_token_usage_across_all_protocols(monkeypatch, fake_session, mock_search):
    patch_config(monkeypatch, max_search_rounds=2)

    s1 = fake_session([_openai_text("ok", usage={
        "prompt_tokens": 500, "prompt_tokens_details": {"cached_tokens": 300}, "completion_tokens": 60,
    })])
    r1 = _run_loop(ea.OpenAIProtocol, s1, _openai_initial([_call()], usage={
        "prompt_tokens": 400, "prompt_tokens_details": {"cached_tokens": 100}, "completion_tokens": 20,
    }))
    assert r1.usage == ea.TokenUsage(500, 400, 80)

    s2 = fake_session([_anthropic_text("ok", usage={
        "input_tokens": 120, "cache_read_input_tokens": 400, "output_tokens": 70,
    })])
    r2 = _run_loop(ea.AnthropicProtocol, s2, _anthropic_initial(
        [{"type": "tool_use", "id": "t1", "name": "web_search", "input": {"query": "q"}}],
        usage={"input_tokens": 80, "cache_read_input_tokens": 100, "output_tokens": 30},
    ))
    assert r2.usage == ea.TokenUsage(200, 500, 100)

    s3 = fake_session([_gemini_text("ok", usage={
        "promptTokenCount": 600, "cachedContentTokenCount": 400,
        "candidatesTokenCount": 50, "thoughtsTokenCount": 25,
    })])
    r3 = _run_loop(ea.GeminiProtocol, s3, _gemini_initial(
        [{"functionCall": {"name": "web_search", "args": {"query": "q"}, "id": "g1"}}],
        usage={"promptTokenCount": 300, "cachedContentTokenCount": 100,
               "candidatesTokenCount": 15, "thoughtsTokenCount": 10},
    ))
    assert r3.usage == ea.TokenUsage(400, 500, 100)


def test_parallel_search_calls_in_single_batch_preserve_order(monkeypatch):
    active = 0
    peak = 0

    async def slow_dispatch(args):
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        await asyncio.sleep(0.02)
        active -= 1
        return f"res:{args['query']}", 1

    monkeypatch.setattr(ea, "_dispatch_web_search", slow_dispatch)
    messages = []
    count = run(ea.OpenAIProtocol.execute_assistant_tool_calls(messages, {
        "tool_calls": [_call("c1", arguments='{"query": "q1"}'), _call("c2", arguments='{"query": "q2"}')]
    }))
    assert count == 2 and peak == 2
    assert [m["tool_call_id"] for m in messages[1:]] == ["c1", "c2"]
    assert [m["content"] for m in messages[1:]] == ["res:q1", "res:q2"]
