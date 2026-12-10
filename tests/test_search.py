"""第三方搜索提供方：BochaSearchProvider / DeepSeekSearchProvider 与统一分发。"""

from __future__ import annotations

import asyncio

import pytest

import easy_ai as ea
from conftest import FakeResponse, run


BOCHA_CFG = {
    "api_key": "bk",
    "api_url": "https://api.bocha.cn/v1/web-search",
    "default_count": 25,
    "default_summary": True,
}

DEEPSEEK_CFG = {
    "api_key": "dk",
    "api_url": "https://api.deepseek.com/v1/tools/search",
    "default_count": 10,
    "default_need_content": False,
    "localization": "",
}


# --------------------------------------------------------------------------
# BochaSearchProvider.is_valid_freshness
# --------------------------------------------------------------------------
@pytest.mark.parametrize(
    "value",
    ["noLimit", "oneDay", "oneWeek", "oneMonth", "oneYear",
     "2026-01-01", "2026-12-31", "2026-01-01..2026-12-31", "2028-02-29"],
)
def test_bocha_freshness_valid(value):
    assert ea.BochaSearchProvider.is_valid_freshness(value) is True


@pytest.mark.parametrize(
    "value",
    ["", "yesterday", "2026-13-01", "2026-02-30", "2026-02-29", "2026-1-1",
     "2026-12-31..2026-01-01", "2026-02-30..2026-03-01", "2026-01-01..2026-02-30",
     "9999-99-99..9999-99-99", 5, None, True, ["noLimit"]],
)
def test_bocha_freshness_invalid(value):
    assert ea.BochaSearchProvider.is_valid_freshness(value) is False


# --------------------------------------------------------------------------
# BochaSearchProvider.search & run_tool_call
# --------------------------------------------------------------------------
def _bocha_payload(results):
    return {"code": 200, "data": {"webPages": {"value": results}}}


def test_bocha_early_rejects():
    assert run(ea.BochaSearchProvider.search({"api_key": ""}, "q")) == ("", 0, False)
    assert run(ea.BochaSearchProvider.search({"api_key": "   "}, "q")) == ("", 0, False)
    assert run(ea.BochaSearchProvider.search(BOCHA_CFG, "")) == ("", 0, False)
    assert run(ea.BochaSearchProvider.search(BOCHA_CFG, "q", freshness="bogus")) == ("", 0, False)


def test_bocha_formats_results_and_dedups_summary(fake_session):
    results = [
        {"name": "标题A", "url": "https://a", "snippet": "摘要A", "summary": "概要A",
         "siteName": "站点A", "datePublished": "2026-01-01"},
        {"name": "标题B", "url": "https://b", "snippet": "摘要B", "summary": "摘要B"},
        {"snippet": "仅摘要"},
    ]
    fake_session([FakeResponse(200, _bocha_payload(results))])
    text, count, ok = run(ea.BochaSearchProvider.search(BOCHA_CFG, "q"))
    assert ok is True and count == 3
    assert text.startswith("[网络搜索结果]")
    assert "1. 标题：标题A" in text
    assert "   来源：站点A" in text and "   时间：2026-01-01" in text
    assert "   全文概要：概要A" in text
    assert text.count("摘要B") == 1
    assert "3. 搜索结果" in text


def test_bocha_empty_and_invalid_items(fake_session):
    fake_session([FakeResponse(200, _bocha_payload([]))])
    assert run(ea.BochaSearchProvider.search(BOCHA_CFG, "q")) == ("", 0, True)

    fake_session([FakeResponse(200, {"code": 200, "data": {"webPages": {}}})])
    assert run(ea.BochaSearchProvider.search(BOCHA_CFG, "q")) == ("", 0, True)

    fake_session([FakeResponse(200, _bocha_payload(["bad", {"name": ""}, {"name": "ok"}]))])
    text, count, ok = run(ea.BochaSearchProvider.search(BOCHA_CFG, "q"))
    assert ok is True and count == 1 and "ok" in text

    fake_session([FakeResponse(200, _bocha_payload(["bad"]))])
    assert run(ea.BochaSearchProvider.search(BOCHA_CFG, "q")) == ("", 0, True)


@pytest.mark.parametrize(
    "response",
    [
        FakeResponse(500, text="boom"),
        FakeResponse(200, raise_json=ValueError("bad json"), text="not json"),
        FakeResponse(200, ["not-a-dict"]),
        FakeResponse(200, {"code": 400, "msg": "bad", "log_id": "x"}),
        FakeResponse(200, {"code": 200}),
        FakeResponse(200, {"code": 200, "data": "x"}),
        FakeResponse(200, {"code": 200, "data": {}}),
        FakeResponse(200, {"code": 200, "data": {"webPages": {"value": "x"}}}),
        asyncio.TimeoutError(),
        RuntimeError("network"),
    ],
)
def test_bocha_error_responses(fake_session, response):
    fake_session([response])
    assert run(ea.BochaSearchProvider.search(BOCHA_CFG, "q")) == ("", 0, False)


def test_bocha_count_summary_and_optional_fields(fake_session):
    for raw_count, expected in [(999, 50), (0, 1), ("25", 25), (True, 25)]:
        session = fake_session([FakeResponse(200, _bocha_payload([]))])
        run(ea.BochaSearchProvider.search(BOCHA_CFG, "q", count=raw_count, summary="yes"))
        body = session.requests[0]["json"]
        assert body["count"] == expected
        assert body["summary"] is True
        assert "include" not in body and "exclude" not in body

    session = fake_session([FakeResponse(200, _bocha_payload([]))])
    run(ea.BochaSearchProvider.search(BOCHA_CFG, "q", include="qq.com", exclude="weibo.com"))
    assert session.requests[0]["json"]["include"] == "qq.com"
    assert session.requests[0]["json"]["exclude"] == "weibo.com"

    # 配置中 default_count 非法或越界时自动钳位/回退，不原样透传
    for bad_default, expected in [(999, 50), (0, 1), ("bad", 25), (True, 25), (None, 25)]:
        cfg = dict(BOCHA_CFG, default_count=bad_default)
        session = fake_session([FakeResponse(200, _bocha_payload([]))])
        run(ea.BochaSearchProvider.search(cfg, "q", count="invalid"))
        assert session.requests[0]["json"]["count"] == expected
        assert f"默认 {expected}" in ea.BochaSearchProvider.tool_parameters(cfg)["properties"]["count"]["description"]


@pytest.mark.parametrize(
    "args",
    [{}, {"query": ""}, {"query": "   "}, {"query": 5}, {"query": "q", "include": 5}, {"query": "q", "exclude": 5}],
)
def test_bocha_tool_call_bad_types(args):
    text, count = run(ea.BochaSearchProvider.run_tool_call(args, BOCHA_CFG))
    assert count == 0 and "参数格式错误" in text


def test_bocha_tool_call_bad_freshness_and_empty_states(fake_session):
    text, count = run(ea.BochaSearchProvider.run_tool_call({"query": "q", "freshness": "nope"}, BOCHA_CFG))
    assert count == 0 and "freshness 参数无效" in text

    # 完整参数透传及 None 可选参数宽容处理
    session = fake_session([FakeResponse(200, _bocha_payload([{"name": "标题", "url": "https://a"}]))])
    text, count = run(ea.BochaSearchProvider.run_tool_call({
        "query": " 关键词 ", "include": " qq.com ", "exclude": " weibo.com ",
        "freshness": "oneWeek", "count": 5, "summary": False,
    }, BOCHA_CFG))
    assert count == 1 and "标题" in text
    assert session.requests[0]["json"] == {
        "query": "关键词", "freshness": "oneWeek", "summary": False,
        "count": 5, "include": "qq.com", "exclude": "weibo.com",
    }

    session = fake_session([FakeResponse(200, _bocha_payload([]))])
    assert run(ea.BochaSearchProvider.run_tool_call({
        "query": "q", "include": None, "exclude": None, "freshness": None,
    }, BOCHA_CFG)) == ("搜索无结果", 0)
    assert session.requests[0]["json"]["freshness"] == "noLimit"

    fake_session([FakeResponse(500, text="err")])
    assert run(ea.BochaSearchProvider.run_tool_call({"query": "q"}, BOCHA_CFG)) == ("搜索失败", 0)


# --------------------------------------------------------------------------
# DeepSeekSearchProvider.search & run_tool_call
# --------------------------------------------------------------------------
def test_deepseek_early_rejects():
    assert run(ea.DeepSeekSearchProvider.search({"api_key": ""}, "q")) == ("", 0, False)
    assert run(ea.DeepSeekSearchProvider.search({"api_key": "  "}, "q")) == ("", 0, False)
    assert run(ea.DeepSeekSearchProvider.search(DEEPSEEK_CFG, "")) == ("", 0, False)
    assert run(ea.DeepSeekSearchProvider.search(DEEPSEEK_CFG, "x" * 129)) == ("", 0, False)


def test_deepseek_formats_results_with_summary_and_content(fake_session, monkeypatch):
    cfg = dict(DEEPSEEK_CFG, localization="北京")
    payload = {
        "results": [
            {
                "title": "DS V4 发布",
                "url": "https://deepseek.com/v4",
                "site_name": "DeepSeek 官网",
                "date": "2026-06-01T00:00:00+00:00",
                "snippet": "简短摘要",
                "summary": "详细概要内容",
                "content": "完整正文内容",
                "rerank_score": 2.8,
            },
            "not-a-dict",
            {"title": "无正文", "url": "https://a", "snippet": "摘要", "summary": "摘要", "content": ""},
        ]
    }
    session = fake_session([FakeResponse(200, payload)])
    text, count, ok = run(ea.DeepSeekSearchProvider.search(
        cfg, "DeepSeek V4", count=5, ori_question="V4 什么时候发布的" * 20, need_content=True
    ))
    assert ok is True and count == 2
    assert "1. 标题：DS V4 发布" in text
    assert "   来源：DeepSeek 官网" in text
    assert "   时间：2026-06-01T00:00:00+00:00" in text
    assert "   全文概要：详细概要内容" in text
    assert "   网页正文：完整正文内容" in text

    req = session.requests[0]
    assert req["url"] == "https://api.deepseek.com/v1/tools/search"
    assert req["headers"]["Authorization"] == "Bearer dk"
    assert req["json"]["count"] == 5
    assert req["json"]["need_content"] is True
    assert req["json"]["localization"] == "北京"
    assert len(req["json"]["ori_question"]) == 128

    # 超长正文与总长度截断保护
    monkeypatch.setattr(ea, "SEARCH_CONTENT_MAX_CHARS", 20)
    monkeypatch.setattr(ea, "SEARCH_TOTAL_MAX_CHARS", 90)
    fake_session([FakeResponse(200, {"results": [
        {"title": "T1", "url": "https://a", "content": "正" * 100},
        {"title": "T2", "url": "https://b", "content": "文" * 100},
    ]})])
    truncated_text, cnt, ok = run(ea.DeepSeekSearchProvider.search(cfg, "q", need_content=True))
    assert ok is True and cnt == 2
    assert "已截断" in truncated_text
    assert len(truncated_text) < 120


def test_deepseek_empty_and_error_responses(fake_session):
    fake_session([FakeResponse(200, {"results": []})])
    assert run(ea.DeepSeekSearchProvider.search(DEEPSEEK_CFG, "q")) == ("", 0, True)

    fake_session([FakeResponse(200, {"results": "not-a-list"})])
    assert run(ea.DeepSeekSearchProvider.search(DEEPSEEK_CFG, "q")) == ("", 0, False)

    fake_session([FakeResponse(500, text="down")])
    assert run(ea.DeepSeekSearchProvider.search(DEEPSEEK_CFG, "q")) == ("", 0, False)


def test_deepseek_tool_call_validation_and_dispatch(fake_session, monkeypatch):
    text, count = run(ea.DeepSeekSearchProvider.run_tool_call({}, DEEPSEEK_CFG))
    assert count == 0 and "参数格式错误" in text

    text, count = run(ea.DeepSeekSearchProvider.run_tool_call({"query": "a" * 129}, DEEPSEEK_CFG))
    assert count == 0 and "128" in text

    text, count = run(ea.DeepSeekSearchProvider.run_tool_call({"query": "q", "ori_question": 123}, DEEPSEEK_CFG))
    assert count == 0 and "ori_question" in text

    # 通过统一分发入口命中 DeepSeekSearchProvider 并验证完整参数透传
    monkeypatch.setattr(ea, "ENABLE_THIRD_SEARCH", True)
    monkeypatch.setattr(ea, "THIRD_SEARCH_PROVIDER", "deepseek")
    monkeypatch.setattr(ea, "THIRD_SEARCH_CONFIGS", {"deepseek": DEEPSEEK_CFG})
    monkeypatch.setattr(ea, "MAX_SEARCH_ROUNDS", 3)
    session = fake_session([FakeResponse(200, {"results": [{"title": "命中", "url": "https://x", "snippet": "s"}]})])
    text, count = run(ea._dispatch_web_search({
        "query": " 测试 ", "count": 4, "ori_question": " 原始问题 ", "need_content": True,
    }))
    assert count == 1 and "命中" in text
    assert session.requests[0]["json"] == {
        "query": "测试", "count": 4, "ori_question": "原始问题", "need_content": True,
    }

    # 未启用或纯空格 api_key 时分发返回提示且不发请求
    monkeypatch.setattr(ea, "THIRD_SEARCH_CONFIGS", {"deepseek": {"api_key": "   "}})
    assert run(ea._dispatch_web_search({"query": "测试"}))[0] == "当前未配置可用的第三方搜索服务"
    monkeypatch.setattr(ea, "ENABLE_THIRD_SEARCH", False)
    text, count = run(ea._dispatch_web_search({"query": "测试"}))
    assert count == 0 and "未配置" in text


def test_build_search_tool_spec_adapts_provider_and_protocol(monkeypatch):
    monkeypatch.setattr(ea, "ENABLE_THIRD_SEARCH", False)
    monkeypatch.setattr(ea, "THIRD_SEARCH_PROVIDER", "deepseek")
    monkeypatch.setattr(ea, "THIRD_SEARCH_CONFIGS", {"deepseek": DEEPSEEK_CFG})
    openai_spec = ea._build_search_tool_spec("openai")
    anth_spec = ea._build_search_tool_spec("anthropic")
    gem_spec = ea._build_search_tool_spec("gemini")
    assert openai_spec["function"]["name"] == "web_search"
    assert "ori_question" in anth_spec["input_schema"]["properties"]
    assert "need_content" in gem_spec["functionDeclarations"][0]["parameters"]["properties"]

    # 配置异常为非 dict 时也能安全生成默认工具声明
    monkeypatch.setattr(ea, "THIRD_SEARCH_CONFIGS", {"deepseek": "corrupted"})
    assert ea._build_search_tool_spec("openai")["function"]["name"] == "web_search"
