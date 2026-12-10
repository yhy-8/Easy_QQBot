"""事件入口：handle_ai_chat / record_chat_history / sync_history_on_startup。"""

from __future__ import annotations

import asyncio

import aiosqlite
import pytest

import easy_ai as ea
from conftest import FakeBot, FakeEvent, MessageSegment, run
from nonebot.adapters.onebot.v11 import Event

GROUP = 10001
OTHER_GROUP = 20002


async def _chat_rows(group=GROUP):
    async with aiosqlite.connect(ea.DB_PATH) as db:
        async with db.execute(f'SELECT content FROM "group_{group}"') as cursor:
            return await cursor.fetchall()


def _at_bot_message(text="你好", bot_id="999"):
    return MessageSegment.at(bot_id) + MessageSegment.text(text)


def _patch_complete(monkeypatch, result=None, error=None, recorder=None):
    async def fake_complete(bot, event, selection, user_input, visual_attachments,
                            qq_nickname, group_nickname):
        if recorder is not None:
            recorder["user_input"] = user_input
            recorder["selection"] = selection
            recorder["visual_attachments"] = visual_attachments
        if error is not None:
            raise error
        return result

    monkeypatch.setattr(ea.chat_service, "complete", fake_complete)


def _chat_completion(text="答案", history=3, images=0, search=None):
    return ea.ChatCompletion(
        reply=ea.ModelReply(text=text, search=search or ea.SearchResult()),
        history_count=history,
        image_count=images,
    )


# ==========================================================================
# handle_ai_chat
# ==========================================================================
def test_non_group_message(monkeypatch):
    with pytest.raises(ea.FinishedException):
        run(ea.handle_ai_chat(FakeBot(), Event()))


def test_non_whitelisted_group_returns(temp_db):
    event = FakeEvent(group_id=99999, message=_at_bot_message())
    # 不应抛 FinishedException，也不应发送／写入
    run(ea.handle_ai_chat(FakeBot(), event))
    assert ea.chat_handler.sent == []


def test_empty_input_sends_heyiwei(temp_db):
    event = FakeEvent(group_id=GROUP, message=[MessageSegment.at("999")])
    with pytest.raises(ea.FinishedException):
        run(ea.handle_ai_chat(FakeBot(), event))
    assert "何意味" in str(ea.chat_handler.sent[-1])


def test_image_without_vision_is_rejected(temp_db):
    # /A 模型 vision=False
    event = FakeEvent(group_id=GROUP, message=[
        MessageSegment.at("999"),
        MessageSegment.text("/A"),
        MessageSegment.image("f.jpg", "猫"),
    ])
    with pytest.raises(ea.FinishedException):
        run(ea.handle_ai_chat(FakeBot(), event))
    assert "不具备图片识别能力" in str(ea.chat_handler.sent[-1])


def test_quick_ack_then_reply_and_save(temp_db, monkeypatch):
    completion = ea.ChatCompletion(
        reply=ea.ModelReply(
            text="正式答案",
            search=ea.SearchResult(True, 2),
            usage=ea.TokenUsage(120, 880, 95),
        ),
        history_count=10,
        image_count=1,
        duration_ms=1234,
        is_cache_extended=True,
    )
    _patch_complete(monkeypatch, result=completion, recorder=None)
    event = FakeEvent(group_id=GROUP, user_id=555, message_id="q100", message=_at_bot_message("你好"))
    with pytest.raises(ea.FinishedException):
        run(ea.handle_ai_chat(FakeBot(self_id="999"), event))

    sent = [str(m) for m in ea.chat_handler.sent]
    assert any("Waiting……" in m for m in sent)
    assert any("模型：" in m and "正式答案" in m for m in sent)

    rows = run(_chat_rows())
    assert any("你好" in r[0] for r in rows)          # 用户触发消息
    assert any("正式答案" in r[0] for r in rows)       # 机器人正式回复

    async def _stats_rows():
        async with aiosqlite.connect(ea.DB_PATH) as db:
            async with db.execute(
                'SELECT bot_id, group_id, user_id, trigger_message_id, '
                'history_count, image_count, search_count, is_cache_extended, '
                'uncached_input_tokens, cached_input_tokens, output_tokens, duration_ms '
                'FROM "reply_stats"'
            ) as cursor:
                return await cursor.fetchall()

    stats = run(_stats_rows())
    assert stats == [("999", GROUP, "555", "q100", 10, 1, 2, 1, 120, 880, 95, 1234)]


def test_quick_ack_disabled(monkeypatch, temp_db):
    monkeypatch.setattr(ea, "ENABLE_QUICK_ACK", False)
    _patch_complete(monkeypatch, result=_chat_completion())
    event = FakeEvent(group_id=GROUP, message=_at_bot_message())
    with pytest.raises(ea.FinishedException):
        run(ea.handle_ai_chat(FakeBot(), event))
    assert not any("Waiting……" in str(m) for m in ea.chat_handler.sent)


def test_prefix_is_stripped_before_complete(temp_db, monkeypatch):
    recorder = {}
    _patch_complete(monkeypatch, result=_chat_completion(), recorder=recorder)
    event = FakeEvent(group_id=GROUP, message=_at_bot_message("/A 解释一下"))
    with pytest.raises(ea.FinishedException):
        run(ea.handle_ai_chat(FakeBot(), event))
    assert recorder["user_input"] == "解释一下"
    assert recorder["selection"].config is ea.MODELS_CONFIG["A"]
    assert recorder["selection"].mode == "serious"


def test_prefix_stripping_does_not_corrupt_quoted_content(temp_db, monkeypatch):
    recorder = {}
    _patch_complete(monkeypatch, result=_chat_completion(), recorder=recorder)
    bot = FakeBot(self_id="999")
    bot.msg_by_id["q1"] = {
        "time": 1_700_000_000,
        "sender": {"user_id": 111, "nickname": "张三", "card": ""},
        "message": [{"type": "text", "data": {"text": "看下 https://example.com/article"}}],
    }
    event = FakeEvent(group_id=GROUP, message=[
        MessageSegment("reply", {"id": "q1"}),
        MessageSegment.at("999"),
        MessageSegment.text(" /a 这链接讲啥"),
    ])
    with pytest.raises(ea.FinishedException):
        run(ea.handle_ai_chat(bot, event))
    assert "https://example.com/article" in recorder["user_input"]
    assert recorder["user_input"].endswith("这链接讲啥")
    assert "\n/a" not in recorder["user_input"]


def test_search_prefix_in_reply(temp_db, monkeypatch):
    _patch_complete(monkeypatch, result=_chat_completion("有搜索结果", search=ea.SearchResult(True, 4)))
    event = FakeEvent(group_id=GROUP, message=_at_bot_message())
    with pytest.raises(ea.FinishedException):
        run(ea.handle_ai_chat(FakeBot(), event))
    assert any("搜索：4" in str(m) for m in ea.chat_handler.sent)


def test_formal_reply_send_failure_uses_build_fallback(temp_db, monkeypatch):
    monkeypatch.setattr(ea, "ENABLE_QUICK_ACK", False)
    monkeypatch.setattr(ea, "SEND_RETRY_TIMEOUT", 0.05)
    monkeypatch.setattr(ea, "SEND_RETRY_INTERVAL", 0.01)
    _patch_complete(monkeypatch, result=_chat_completion("敏感正文"))

    orig_send = ea.chat_handler.send

    async def send_block_formal(msg):
        if "敏感正文" in str(msg):
            raise RuntimeError("napcat风控拦截")
        return await orig_send(msg)

    monkeypatch.setattr(ea.chat_handler, "send", send_block_formal)
    event = FakeEvent(group_id=GROUP, message=_at_bot_message())
    with pytest.raises(ea.FinishedException):
        run(ea.handle_ai_chat(FakeBot(), event))
    assert any("消息发送失败，原因：napcat风控拦截" in str(m) for m in ea.chat_handler.sent)


@pytest.mark.parametrize(
    "error,expected",
    [
        (ea.UnsupportedAPITypeError("x"), "API格式设置错误"),
        (ea.ModelHTTPError("upstream"), "请求失败"),
        (asyncio.TimeoutError(), "请求超时"),
        (RuntimeError("boom"), "调用出错"),
    ],
)
def test_error_branches(temp_db, monkeypatch, error, expected):
    _patch_complete(monkeypatch, error=error)
    event = FakeEvent(group_id=GROUP, message=_at_bot_message())
    with pytest.raises(ea.FinishedException):
        run(ea.handle_ai_chat(FakeBot(), event))
    assert any(expected in str(m) for m in ea.chat_handler.sent)


def test_finished_exception_from_complete_is_reraised(temp_db, monkeypatch):
    _patch_complete(monkeypatch, error=ea.FinishedException())
    event = FakeEvent(group_id=GROUP, message=_at_bot_message())
    with pytest.raises(ea.FinishedException):
        run(ea.handle_ai_chat(FakeBot(), event))


def test_quote_without_at_is_saved_but_not_answered(temp_db):
    event = FakeEvent(group_id=GROUP, to_me=True, message=[
        MessageSegment("reply", {"id": "m1"}),
        MessageSegment.text("追问"),
    ])
    with pytest.raises(ea.FinishedException):
        run(ea.handle_ai_chat(FakeBot(), event))
    assert ea.chat_handler.sent == []
    assert len(run(_chat_rows())) == 1


# ==========================================================================
# record_chat_history
# ==========================================================================
def test_record_skips_non_group(temp_db):
    run(ea.record_chat_history(FakeBot(), Event()))
    assert run(_chat_rows()) == []


def test_record_skips_non_whitelist(temp_db):
    event = FakeEvent(group_id=99999, message=[MessageSegment.text("hi")])
    run(ea.record_chat_history(FakeBot(), event))
    assert run(_chat_rows()) == []


def test_record_skips_message_to_bot(temp_db):
    event = FakeEvent(group_id=GROUP, message=_at_bot_message("hi"))
    run(ea.record_chat_history(FakeBot(), event))
    assert run(_chat_rows()) == []


def test_record_normal_message(temp_db):
    event = FakeEvent(group_id=GROUP, user_id=555, message=[MessageSegment.text("群聊内容")],
                      nickname="qqnick", card="群名片")
    run(ea.record_chat_history(FakeBot(), event))
    rows = run(_chat_rows())
    assert rows == [("群聊内容",)]


# ==========================================================================
# sync_history_on_startup
# ==========================================================================
def _history_message(message_id, text, user_id=1, nickname="nick", card="", time=100):
    return {
        "message_id": message_id,
        "time": time,
        "sender": {"user_id": user_id, "nickname": nickname, "card": card},
        "message": [{"type": "text", "data": {"text": text}}],
    }


def test_sync_sets_nickname_and_inserts(temp_db):
    bot = FakeBot(nickname="真实昵称")
    bot.group_history[GROUP] = {"messages": [
        _history_message("h1", "第一条"),
        _history_message("h2", "第二条"),
    ]}
    run(ea.sync_history_on_startup(bot))
    assert ea._bot_nickname == "真实昵称"
    assert len(run(_chat_rows())) == 2


def test_sync_skips_empty_content(temp_db):
    bot = FakeBot()
    bot.group_history[GROUP] = {"messages": [
        _history_message("h1", ""),
        _history_message("h2", "有效"),
    ]}
    run(ea.sync_history_on_startup(bot))
    rows = run(_chat_rows())
    assert rows == [("有效",)]


def test_sync_single_group_failure_does_not_block_others(temp_db, monkeypatch):
    monkeypatch.setattr(ea, "ALLOWED_GROUPS", [GROUP, OTHER_GROUP])
    run(ea.init_db())
    bot = FakeBot()
    bot.group_history[GROUP] = RuntimeError("api down")
    bot.group_history[OTHER_GROUP] = {"messages": [_history_message("h1", "其他群")]}
    run(ea.sync_history_on_startup(bot))
    assert run(_chat_rows(GROUP)) == []
    assert len(run(_chat_rows(OTHER_GROUP))) == 1


def test_sync_malformed_message_is_isolated(temp_db):
    bot = FakeBot()
    bot.group_history[GROUP] = {"messages": [
        "not-a-dict",
        _history_message("h1", "good"),
    ]}
    run(ea.sync_history_on_startup(bot))
    assert run(_chat_rows()) == [("good",)]


def test_sync_login_info_failure_keeps_nickname(temp_db, monkeypatch):
    bot = FakeBot()

    async def boom():
        raise RuntimeError("no login info")

    monkeypatch.setattr(bot, "get_login_info", boom)
    run(ea.sync_history_on_startup(bot))
    assert ea._bot_nickname == "AI助手"


def test_sync_skips_bot_waiting_ack_but_keeps_formal_reply_and_user_msg(temp_db):
    bot = FakeBot(self_id="999")
    bot.group_history[GROUP] = {"messages": [
        {
            "message_id": "w1",
            "time": 100,
            "sender": {"user_id": 999, "nickname": "AI助手", "card": ""},
            "message": [
                {"type": "at", "data": {"qq": "555"}},
                {"type": "text", "data": {"text": "（ds-v4.1-flash，CAS）Waiting……"}},
            ],
        },
        {
            "message_id": "w2",
            "time": 101,
            "sender": {"user_id": 999, "nickname": "AI助手", "card": ""},
            "message": [
                {"type": "at", "data": {"qq": "555"}},
                {"type": "text", "data": {"text": " （ds-v4.1-flash，SER）Waiting……"}},
            ],
        },
        {
            "message_id": "r1",
            "time": 102,
            "sender": {"user_id": 999, "nickname": "AI助手", "card": ""},
            "message": [
                {"type": "at", "data": {"qq": "555"}},
                {"type": "text", "data": {"text": "\n模型：ds-v4.1-flash，记录：50\n正式回复"}},
            ],
        },
        {
            "message_id": "u1",
            "time": 103,
            "sender": {"user_id": 555, "nickname": "群友", "card": ""},
            "message": [
                {"type": "at", "data": {"qq": "999"}},
                {"type": "text", "data": {"text": "（ds-v4.1-flash，CAS）Waiting……"}},
            ],
        },
    ]}
    run(ea.sync_history_on_startup(bot))
    rows = [r[0] for r in run(_chat_rows())]
    assert len(rows) == 2
    assert any("正式回复" in r for r in rows)
    assert any("Waiting……" in r for r in rows)  # 普通群友发的不跳过
