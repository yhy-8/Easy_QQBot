"""发送与落库：无限重发、超时收口、备用提示、Waiting 不入库。"""

from __future__ import annotations

import asyncio

import aiosqlite
import pytest

import easy_ai as ea
from conftest import FakeBot, FakeEvent, MessageSegment, patch_config, run

GROUP = 10001


async def _chat_rows():
    async with aiosqlite.connect(ea.config.db_path) as db:
        async with db.execute(f'SELECT content FROM "group_{GROUP}"') as cursor:
            return await cursor.fetchall()


def _formal_msg(text="正式正文"):
    return MessageSegment.at(555) + "\n" + MessageSegment.text(text)


# --------------------------------------------------------------------------
# _send_loop
# --------------------------------------------------------------------------
def test_send_loop_retries_until_success(logger, monkeypatch):
    patch_config(monkeypatch, send_retry_interval=0.01)
    matcher = ea.chat_handler
    matcher.fail_sends = 3
    result = run(ea._send_loop(matcher, "msg", "测试"))
    assert result == {"message_id": "sent-1"}
    assert len(matcher.sent) == 1
    warnings = [m for level, m in logger.records if level == "warning"]
    assert len(warnings) == 3


def test_send_loop_records_last_error(monkeypatch):
    patch_config(monkeypatch, send_retry_interval=0.01)
    matcher = ea.chat_handler
    last_error = []

    async def send(msg):
        raise RuntimeError("napcat 原始错误")

    monkeypatch.setattr(matcher, "send", send)
    with pytest.raises(asyncio.TimeoutError):
        run(asyncio.wait_for(ea._send_loop(matcher, "msg", "测试", last_error), timeout=0.05))
    assert "napcat 原始错误" in str(last_error[0])


# --------------------------------------------------------------------------
# 快速回复（Waiting……）
# --------------------------------------------------------------------------
def test_quick_ack_not_saved_and_not_finished(temp_db):
    matcher = ea.chat_handler
    event = FakeEvent(group_id=GROUP)
    run(ea.send_and_save(FakeBot(), event, matcher, _formal_msg("Waiting……"), is_finish=False))
    assert run(_chat_rows()) == []
    assert matcher.finish_calls == 0
    assert len(matcher.sent) == 1


# --------------------------------------------------------------------------
# 正式回复
# --------------------------------------------------------------------------
def test_formal_reply_saved_and_finishes(temp_db):
    matcher = ea.chat_handler
    event = FakeEvent(group_id=GROUP, user_id=555)
    with pytest.raises(ea.FinishedException):
        run(ea.send_and_save(FakeBot(), event, matcher, _formal_msg("正式正文"), is_finish=True))
    rows = run(_chat_rows())
    assert len(rows) == 1
    assert "正式正文" in rows[0][0]
    assert matcher.finish_calls == 1


def test_timeout_fallback_uses_napcat_reason(temp_db, monkeypatch):
    patch_config(monkeypatch, send_retry_timeout=0.05)
    patch_config(monkeypatch, send_retry_interval=0.01)
    matcher = ea.chat_handler
    event = FakeEvent(group_id=GROUP, user_id=555)
    formal = _formal_msg("会被拦截")

    async def send(msg):
        if msg is formal:
            raise RuntimeError("napcat: blocked")
        matcher.sent.append(msg)
        return {"message_id": "fallback-1"}

    monkeypatch.setattr(matcher, "send", send)
    fallback = lambda reason: _formal_msg(f"（消息发送失败，原因：{reason}）")
    with pytest.raises(ea.FinishedException):
        run(ea.send_and_save(FakeBot(), event, matcher, formal,
                             is_finish=True, fallback_msg=fallback))
    rows = run(_chat_rows())
    assert len(rows) == 1
    assert "消息发送失败，原因：napcat: blocked" in rows[0][0]


def test_timeout_fallback_empty_error_uses_exception_name(temp_db, monkeypatch):
    patch_config(monkeypatch, send_retry_timeout=0.05)
    patch_config(monkeypatch, send_retry_interval=0.01)
    matcher = ea.chat_handler
    event = FakeEvent(group_id=GROUP, user_id=555)
    formal = _formal_msg("超时测试")

    async def send(msg):
        if msg is formal:
            raise asyncio.TimeoutError()
        matcher.sent.append(msg)
        return {"message_id": "fallback-2"}

    monkeypatch.setattr(matcher, "send", send)
    fallback = lambda reason: _formal_msg(f"（原因：{reason}）")
    with pytest.raises(ea.FinishedException):
        run(ea.send_and_save(FakeBot(), event, matcher, formal,
                             is_finish=True, fallback_msg=fallback))
    assert "（原因：TimeoutError）" in str(matcher.sent[-1])


def test_send_result_without_message_id_is_not_saved(temp_db):
    matcher = ea.chat_handler
    matcher.send_result = {"status": "ok"}
    event = FakeEvent(group_id=GROUP)
    with pytest.raises(ea.FinishedException):
        run(ea.send_and_save(FakeBot(), event, matcher, _formal_msg(), is_finish=True))
    assert run(_chat_rows()) == []


def test_send_result_none_is_not_saved(temp_db):
    matcher = ea.chat_handler
    matcher.send_result = None
    event = FakeEvent(group_id=GROUP)
    with pytest.raises(ea.FinishedException):
        run(ea.send_and_save(FakeBot(), event, matcher, _formal_msg(), is_finish=True))
    assert run(_chat_rows()) == []


def test_save_failure_is_swallowed(temp_db, monkeypatch, logger):
    matcher = ea.chat_handler
    event = FakeEvent(group_id=GROUP)

    async def boom(*args, **kwargs):
        raise RuntimeError("save failed")

    monkeypatch.setattr(ea, "parse_message_content", boom)
    with pytest.raises(ea.FinishedException):
        run(ea.send_and_save(FakeBot(), event, matcher, _formal_msg(), is_finish=True))
    assert logger.contains("exception")


# --------------------------------------------------------------------------
# 超时与备用提示
# --------------------------------------------------------------------------
def test_timeout_uses_fallback_and_saves_fallback(temp_db, monkeypatch):
    patch_config(monkeypatch, send_retry_timeout=0.05)
    matcher = ea.chat_handler
    event = FakeEvent(group_id=GROUP)
    formal = _formal_msg("会被拦截")
    fallback = _formal_msg("消息被拦截，发送失败")

    async def send(msg):
        await asyncio.sleep(0)  # 让出事件循环，使 wait_for 超时能生效
        if msg is formal:
            raise RuntimeError("blocked")
        matcher.sent.append(msg)
        return {"message_id": "fallback-1"}

    monkeypatch.setattr(matcher, "send", send)
    with pytest.raises(ea.FinishedException):
        run(ea.send_and_save(FakeBot(), event, matcher, formal,
                             is_finish=True, fallback_msg=fallback))
    rows = run(_chat_rows())
    assert len(rows) == 1
    assert "消息被拦截，发送失败" in rows[0][0]


def test_timeout_without_fallback_does_not_finish(temp_db, monkeypatch):
    patch_config(monkeypatch, send_retry_timeout=0.05)
    matcher = ea.chat_handler
    event = FakeEvent(group_id=GROUP)

    async def send(msg):
        await asyncio.sleep(0)
        raise RuntimeError("always blocked")

    monkeypatch.setattr(matcher, "send", send)
    run(ea.send_and_save(FakeBot(), event, matcher, _formal_msg(), is_finish=False))
    assert matcher.finish_calls == 0
    assert run(_chat_rows()) == []


def test_fallback_also_times_out_is_swallowed(temp_db, monkeypatch, logger):
    patch_config(monkeypatch, send_retry_timeout=0.05)
    matcher = ea.chat_handler
    event = FakeEvent(group_id=GROUP)

    async def send(msg):
        await asyncio.sleep(0)
        raise RuntimeError("always blocked")

    monkeypatch.setattr(matcher, "send", send)
    with pytest.raises(ea.FinishedException):
        run(ea.send_and_save(FakeBot(), event, matcher, _formal_msg(),
                             is_finish=True, fallback_msg=_formal_msg("备用")))
    assert run(_chat_rows()) == []
    assert any("备用提示" in m for _, m in logger.records)


def test_save_uses_cached_nickname_when_login_info_fails(temp_db, monkeypatch):
    monkeypatch.setattr(ea, "_bot_nickname", "缓存昵称")
    matcher = ea.chat_handler
    event = FakeEvent(group_id=GROUP)
    bot = FakeBot(self_id="999")
    bot.member_info[(GROUP, 999)] = {"nickname": "ignored", "card": "群内名片"}

    async def boom():
        raise RuntimeError("no login info")

    monkeypatch.setattr(bot, "get_login_info", boom)
    with pytest.raises(ea.FinishedException):
        run(ea.send_and_save(bot, event, matcher, _formal_msg("正文"), is_finish=True))
    assert len(run(_chat_rows())) == 1

    async def _names():
        async with aiosqlite.connect(ea.config.db_path) as db:
            u = await (await db.execute('SELECT qq_nickname FROM "user_info" WHERE user_id = "999"')).fetchone()
            ug = await (await db.execute(
                'SELECT group_nickname FROM "user_group_info" WHERE user_id = "999" AND group_id = ?',
                (GROUP,),
            )).fetchone()
            return u[0], ug[0]

    assert run(_names()) == ("缓存昵称", "群内名片")


def test_save_preserves_login_nickname_when_group_member_info_fails(temp_db):
    matcher = ea.chat_handler
    event = FakeEvent(group_id=GROUP)
    bot = FakeBot(self_id="999", nickname="真实QQ昵称")
    bot.member_info[(GROUP, 999)] = RuntimeError("member api down")
    with pytest.raises(ea.FinishedException):
        run(ea.send_and_save(bot, event, matcher, _formal_msg("正文"), is_finish=True))

    async def _names():
        async with aiosqlite.connect(ea.config.db_path) as db:
            u = await (await db.execute('SELECT qq_nickname FROM "user_info" WHERE user_id = "999"')).fetchone()
            ug = await (await db.execute(
                'SELECT group_nickname FROM "user_group_info" WHERE user_id = "999" AND group_id = ?',
                (GROUP,),
            )).fetchone()
            return u[0], ug[0]

    assert run(_names()) == ("真实QQ昵称", "真实QQ昵称")
