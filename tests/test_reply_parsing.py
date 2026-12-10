"""协议回包解析：正文提取、原生搜索统计、Anthropic/Gemini 回复解析与三协议 Token 统计。"""

from __future__ import annotations

import pytest

import easy_ai as ea


def _sel(api_type="openai", search=False):
    return ea.ModelSelection(
        mode="casual",
        prefix_to_remove="",
        config={
            "api_key": "k", "api_url": "https://host", "name": "m",
            "api_type": api_type, "model_id": "mid", "vision": False, "search": search,
        },
    )


# --------------------------------------------------------------------------
# _get_openai_message / _get_gemini_content
# --------------------------------------------------------------------------
@pytest.mark.parametrize("data", [None, [], "x", 3, {}, {"choices": []}, {"choices": [None]}])
def test_get_openai_message_malformed(data):
    assert ea._get_openai_message(data) == {}


def test_get_openai_message_non_dict_message():
    assert ea._get_openai_message({"choices": [{"message": "bad"}]}) == {}


def test_get_openai_message_ok():
    assert ea._get_openai_message({"choices": [{"message": {"content": "hi"}}]}) == {"content": "hi"}


@pytest.mark.parametrize(
    "data",
    [None, [], "x", {}, {"candidates": []}, {"candidates": [None]}, {"candidates": [{"content": "bad"}]}],
)
def test_get_gemini_content_malformed(data):
    assert ea._get_gemini_content(data) == {}


def test_get_gemini_content_ok():
    payload = {"candidates": [{"content": {"parts": [{"text": "x"}]}}]}
    assert ea._get_gemini_content(payload) == {"parts": [{"text": "x"}]}


# --------------------------------------------------------------------------
# Protocol.extract_text
# --------------------------------------------------------------------------
def test_extract_openai_ok():
    assert ea.OpenAIProtocol.extract_text({"choices": [{"message": {"content": "  hello  "}}]}) == "hello"


@pytest.mark.parametrize("content", [None, 123, "", "   "])
def test_extract_openai_non_string(content):
    assert ea.OpenAIProtocol.extract_text({"choices": [{"message": {"content": content}}]}) == ""


def test_extract_openai_malformed():
    assert ea.OpenAIProtocol.extract_text("not-a-dict") == ""


def test_extract_anthropic_joins_text_blocks_and_skips_thinking():
    data = {
        "content": [
            {"type": "thinking", "thinking": "secret"},
            {"type": "text", "text": "answer "},
            {"type": "server_tool_use", "name": "web_search"},
            {"type": "text", "text": "done"},
            {"type": "tool_use", "name": "web_search"},
        ]
    }
    assert ea.AnthropicProtocol.extract_text(data) == "answer done"


@pytest.mark.parametrize(
    "data",
    ["not-a-dict", {}, {"content": "not-a-list"}, {"content": [None, {"type": "text", "text": 5}]}],
)
def test_extract_anthropic_malformed(data):
    assert ea.AnthropicProtocol.extract_text(data) == ""


def test_extract_gemini_skips_thought_and_takes_last_text():
    data = {"candidates": [{"content": {"parts": [
        {"text": "first"},
        {"thought": True, "text": "chain of thought"},
        {"text": ""},
        {"text": "final"},
    ]}}]}
    assert ea.GeminiProtocol.extract_text(data) == "final"


def test_extract_gemini_skips_blank_parts():
    data = {"candidates": [{"content": {"parts": [
        {"text": "正文"},
        {"text": "   "},
    ]}}]}
    assert ea.GeminiProtocol.extract_text(data) == "正文"


@pytest.mark.parametrize(
    "data",
    [{}, {"candidates": []}, {"candidates": [{"content": {"parts": "x"}}]},
     {"candidates": [{"content": {"parts": [{"text": 5}]}}]}],
)
def test_extract_gemini_malformed(data):
    assert ea.GeminiProtocol.extract_text(data) == ""


# --------------------------------------------------------------------------
# _parse_openai_native_search_response
# --------------------------------------------------------------------------
def test_native_search_without_adapter_hides_search():
    reply = ea._parse_openai_native_search_response({"choices": []}, "text", "")
    assert reply.text == "text"
    assert reply.search.prefix_value() is None


def test_native_search_tool_calls_count():
    data = {"choices": [{"message": {"content": "x", "tool_calls": [{}, {}]}}]}
    reply = ea._parse_openai_native_search_response(data, "x", "generic_search")
    assert reply.search.performed is True
    assert reply.search.count == 2


def test_native_search_server_side_tool_usage():
    data = {
        "usage": {
            "server_side_tool_usage": {
                "WEB_SEARCH": 2,
                "FILE_SEARCH": 1,
                "NEG_SEARCH": -5,
                "other": 9,
                "bad": "3",
            }
        }
    }
    reply = ea._parse_openai_native_search_response(data, "x", "generic_search")
    assert reply.search.count == 3


def test_native_search_server_side_zero_falls_back_to_total():
    data = {"usage": {
        "server_side_tool_usage": {"OTHER": 5},
        "num_sources_used": 4,
    }}
    reply = ea._parse_openai_native_search_response(data, "x", "generic_search")
    assert reply.search.performed is True
    assert reply.search.count == 4


def test_native_search_num_sources_used_fallback():
    assert ea._parse_openai_native_search_response(
        {"usage": {"num_server_side_tools_used": 4}}, "x", "generic_search").search.count == 4
    assert ea._parse_openai_native_search_response(
        {"num_sources_used": 1}, "x", "generic_search").search.count == 1


def test_native_search_citations_and_sources():
    assert ea._parse_openai_native_search_response(
        {"citations": ["a", "b"]}, "x", "generic_search").search.count == 2
    assert ea._parse_openai_native_search_response(
        {"sources": ["a"]}, "x", "generic_search").search.count == 1


def test_native_search_no_evidence_and_non_dict():
    assert ea._parse_openai_native_search_response({"usage": {}}, "x", "generic_search").search.performed is None
    assert ea._parse_openai_native_search_response([], "x", "generic_search").search.performed is None
    assert ea._parse_openai_native_search_response({"usage": "bad"}, "x", "generic_search").search.performed is None


# --------------------------------------------------------------------------
# AnthropicProtocol.parse_reply / GeminiProtocol.parse_reply
# --------------------------------------------------------------------------
def test_anthropic_parse_reply():
    data = {
        "content": [{"type": "text", "text": "answer"}],
        "usage": {"input_tokens": 100, "cache_read_input_tokens": 400, "output_tokens": 50,
                  "server_tool_use": {"web_search_requests": 5}},
    }
    reply = ea.AnthropicProtocol.parse_reply(data, _sel("anthropic", search=True))
    assert reply.text == "answer"
    assert reply.search.prefix_value() == "5"
    assert reply.usage == ea.TokenUsage(100, 400, 50)

    # 未搜索 / 0 次 / 关搜索均隐藏搜索字段
    assert ea.AnthropicProtocol.parse_reply(
        {"content": [{"type": "text", "text": "a"}], "usage": {}},
        _sel("anthropic", search=True)).search.prefix_value() is None
    assert ea.AnthropicProtocol.parse_reply(
        {"content": [{"type": "text", "text": "a"}], "usage": {"server_tool_use": {"web_search_requests": 0}}},
        _sel("anthropic", search=True)).search.prefix_value() is None
    assert ea.AnthropicProtocol.parse_reply(data, _sel("anthropic", search=False)).search.prefix_value() is None


def test_gemini_parse_reply():
    data = {"candidates": [{"content": {"parts": [{"text": "a"}]},
                            "groundingMetadata": {"webSearchQueries": ["q1", "q2"]}}]}
    reply = ea.GeminiProtocol.parse_reply(data, _sel("gemini", search=True))
    assert reply.text == "a"
    assert reply.search.count == 2

    chunks_data = {"candidates": [{"content": {"parts": [{"text": "a"}]},
                                   "groundingMetadata": {"groundingChunks": [
                                       {"web": {}}, {"web": {}}, {"other": 1}]}}]}
    assert ea.GeminiProtocol.parse_reply(chunks_data, _sel("gemini", search=True)).search.prefix_value() == "2"

    assert ea.GeminiProtocol.parse_reply(
        {"candidates": [{"content": {"parts": [{"text": "a"}]},
                         "groundingMetadata": {"groundingChunks": [None, "bad", {"other": 1}]}}]},
        _sel("gemini", search=True)).search.prefix_value() is None
    assert ea.GeminiProtocol.parse_reply(
        {"candidates": [{"content": {"parts": [{"text": "a"}]},
                         "groundingMetadata": "malformed"}]},
        _sel("gemini", search=True)).search.prefix_value() is None
    assert ea.GeminiProtocol.parse_reply(
        {"candidates": [{"content": {"parts": [{"text": "a"}]}}]},
        _sel("gemini", search=True)).search.prefix_value() is None
    assert ea.GeminiProtocol.parse_reply(data, _sel("gemini", search=False)).search.prefix_value() is None


# --------------------------------------------------------------------------
# Protocol.extract_usage
# --------------------------------------------------------------------------
def test_extract_usage_openai_standard_and_deepseek():
    assert ea.OpenAIProtocol.extract_usage({
        "usage": {
            "prompt_tokens": 1000,
            "prompt_tokens_details": {"cached_tokens": 800},
            "completion_tokens": 120,
        }
    }) == ea.TokenUsage(200, 800, 120)

    assert ea.OpenAIProtocol.extract_usage({
        "usage": {
            "prompt_tokens": 1000,
            "prompt_cache_hit_tokens": 750,
            "prompt_cache_miss_tokens": 250,
            "completion_tokens": 90,
        }
    }) == ea.TokenUsage(250, 750, 90)

    assert ea.OpenAIProtocol.extract_usage({
        "usage": {"prompt_tokens": 300, "completion_tokens": 50}
    }) == ea.TokenUsage(300, 0, 50)


def test_extract_usage_anthropic():
    assert ea.AnthropicProtocol.extract_usage({
        "usage": {
            "input_tokens": 200,
            "cache_creation_input_tokens": 50,
            "cache_read_input_tokens": 800,
            "output_tokens": 150,
        }
    }) == ea.TokenUsage(250, 800, 150)


def test_extract_usage_gemini_with_thoughts_and_tool_prompt():
    assert ea.GeminiProtocol.extract_usage({
        "usageMetadata": {
            "promptTokenCount": 1000,
            "cachedContentTokenCount": 600,
            "toolUsePromptTokenCount": 248,
            "candidatesTokenCount": 80,
            "thoughtsTokenCount": 140,
        }
    }) == ea.TokenUsage(648, 600, 220)


@pytest.mark.parametrize(
    "protocol,data",
    [
        (ea.OpenAIProtocol, "bad"),
        (ea.OpenAIProtocol, {}),
        (ea.OpenAIProtocol, {"usage": "bad"}),
        (ea.OpenAIProtocol, {"usage": {"prompt_tokens": True, "completion_tokens": -5}}),
        (ea.AnthropicProtocol, "bad"),
        (ea.AnthropicProtocol, {"usage": "bad"}),
        (ea.GeminiProtocol, "bad"),
        (ea.GeminiProtocol, {"usageMetadata": "bad"}),
    ],
)
def test_extract_usage_malformed_and_invalid(protocol, data):
    assert protocol.extract_usage(data) == ea.TokenUsage(0, 0, 0)
