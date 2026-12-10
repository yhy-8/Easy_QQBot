"""数据库：初始化、写入不变量、历史查询与格式化。"""

from __future__ import annotations

import datetime

import aiosqlite
import pytest

import easy_ai as ea
from conftest import run

GROUP = 10001


async def _fetchall(sql, params=()):
    async with aiosqlite.connect(ea.DB_PATH) as db:
        async with db.execute(sql, params) as cursor:
            return await cursor.fetchall()


def _row_id(message_id):
    rows = run(_fetchall(
        f'SELECT id FROM "group_{GROUP}" WHERE message_id = ? ORDER BY id DESC LIMIT 1',
        (str(message_id),),
    ))
    return rows[0][0] if rows else None


# --------------------------------------------------------------------------
# init_db
# --------------------------------------------------------------------------
def test_init_db_creates_tables_and_index(temp_db):
    tables = {r[0] for r in run(_fetchall("SELECT name FROM sqlite_master WHERE type='table'"))}
    assert {"user_info", "user_group_info", "reply_stats", f"group_{GROUP}"} <= tables
    indexes = {r[0] for r in run(_fetchall("SELECT name FROM sqlite_master WHERE type='index'"))}
    assert f"idx_group_{GROUP}_timestamp" in indexes
    assert f"idx_group_{GROUP}_dedup" in indexes
    assert "idx_reply_stats_timestamp" in indexes
    cols = run(_fetchall(f'PRAGMA table_info("group_{GROUP}")'))
    assert [(c[1], c[2], c[5]) for c in cols] == [
        ("id", "INTEGER", 1),
        ("message_id", "TEXT", 0),
        ("timestamp", "INTEGER", 0),
        ("user_id", "TEXT", 0),
        ("content", "TEXT", 0),
    ]


def test_init_db_is_idempotent(monkeypatch, temp_db):
    run(ea.insert_message_to_db("m1", GROUP, 100, "u1", "qq", "grp", "hello"))
    run(ea.init_db())
    assert len(run(_fetchall(f'SELECT * FROM "group_{GROUP}"'))) == 1


# --------------------------------------------------------------------------
# insert_message_to_db
# --------------------------------------------------------------------------
def test_insert_writes_chat_and_user_tables(temp_db):
    run(ea.insert_message_to_db("m1", GROUP, 100, "u1", "qqnick", "groupcard", "hello"))
    chat = run(_fetchall(f'SELECT message_id, timestamp, user_id, content FROM "group_{GROUP}"'))
    assert chat == [("m1", 100, "u1", "hello")]
    user = run(_fetchall('SELECT user_id, qq_nickname, last_global_speak_time FROM "user_info"'))
    assert user == [("u1", "qqnick", 100)]
    group_user = run(_fetchall(
        'SELECT user_id, group_id, group_nickname, last_group_speak_time FROM "user_group_info"'))
    assert group_user == [("u1", GROUP, "groupcard", 100)]


def test_insert_dedupes_within_window_and_updates_newer_user(temp_db):
    run(ea.insert_message_to_db("m1", GROUP, 100, "u1", "old", "oldcard", "first"))
    run(ea.insert_message_to_db("m1", GROUP, 200, "u1", "new", "newcard", "second"))
    chat = run(_fetchall(f'SELECT content FROM "group_{GROUP}"'))
    assert chat == [("first",)]
    user = run(_fetchall('SELECT qq_nickname, last_global_speak_time FROM "user_info"'))
    assert user == [("new", 200)]


def test_insert_allows_same_message_id_outside_window_or_other_user(temp_db):
    run(ea.insert_message_to_db("m1", GROUP, 100, "u1", "q1", "g1", "old_msg"))
    run(ea.insert_message_to_db("m1", GROUP, 150, "u2", "q2", "g2", "other_user"))
    run(ea.insert_message_to_db(
        "m1", GROUP, 100 + ea.MESSAGE_DEDUP_WINDOW + 1, "u1", "q1", "g1", "new_msg"
    ))
    chat = run(_fetchall(f'SELECT content FROM "group_{GROUP}" ORDER BY id'))
    assert chat == [("old_msg",), ("other_user",), ("new_msg",)]


def test_insert_does_not_regress_user_info_on_older_timestamp(temp_db):
    run(ea.insert_message_to_db("m2", GROUP, 200, "u1", "new_qq", "new_card", "newer"))
    run(ea.insert_message_to_db("m1", GROUP, 100, "u1", "old_qq", "old_card", "older"))
    user = run(_fetchall('SELECT qq_nickname, last_global_speak_time FROM "user_info"'))
    assert user == [("new_qq", 200)]
    group_user = run(_fetchall(
        'SELECT group_nickname, last_group_speak_time FROM "user_group_info"'))
    assert group_user == [("new_card", 200)]


@pytest.mark.parametrize("content", ["", None])
def test_insert_skips_empty_content(temp_db, content):
    run(ea.insert_message_to_db("m1", GROUP, 100, "u1", "qq", "grp", content))
    assert run(_fetchall(f'SELECT * FROM "group_{GROUP}"')) == []
    assert run(_fetchall('SELECT * FROM "user_info"')) == []


def test_insert_skips_non_whitelisted_group(temp_db):
    run(ea.insert_message_to_db("m1", 99999, 100, "u1", "qq", "grp", "hello"))
    assert run(_fetchall(f'SELECT * FROM "group_{GROUP}"')) == []


def test_insert_swallows_db_errors(monkeypatch, temp_db, logger):
    real_connect = aiosqlite.connect

    def broken_connect(*args, **kwargs):
        raise RuntimeError("db down")

    monkeypatch.setattr(aiosqlite, "connect", broken_connect)
    run(ea.insert_message_to_db("m1", GROUP, 100, "u1", "qq", "grp", "hello"))
    assert logger.contains("exception")
    monkeypatch.setattr(aiosqlite, "connect", real_connect)


def test_insert_messages_batch_handles_empty_and_non_whitelist(temp_db):
    assert run(ea.insert_messages_batch(99999, [("m1", 100, "u1", "q", "g", "hi")])) == 0
    assert run(ea.insert_messages_batch(GROUP, [("m1", 100, "u1", "q", "g", "")])) == 0
    assert run(ea.insert_messages_batch(GROUP, [
        ("m1", 100, "u1", "q1", "g1", "一"),
        ("m2", 101, "u2", "q2", "g2", "二"),
    ])) == 2
    assert run(_fetchall(f'SELECT content FROM "group_{GROUP}" ORDER BY id')) == [("一",), ("二",)]


# --------------------------------------------------------------------------
# insert_reply_stats
# --------------------------------------------------------------------------
def test_insert_reply_stats_writes_row(temp_db):
    run(ea.insert_reply_stats(
        timestamp=1_700_000_000,
        bot_id="999",
        group_id=GROUP,
        user_id="555",
        trigger_message_id="m1",
        model_name="ds-v4.1-flash",
        model_id="deepseek-flash",
        mode="casual",
        history_count=50,
        image_count=1,
        search_count=2,
        is_cache_extended=True,
        usage=ea.TokenUsage(300, 1200, 180),
        duration_ms=2450,
    ))
    rows = run(_fetchall(
        'SELECT timestamp, bot_id, group_id, user_id, trigger_message_id, '
        'model_name, model_id, mode, history_count, image_count, search_count, '
        'is_cache_extended, uncached_input_tokens, cached_input_tokens, '
        'output_tokens, duration_ms FROM "reply_stats"'
    ))
    assert rows == [(
        1_700_000_000, "999", GROUP, "555", "m1",
        "ds-v4.1-flash", "deepseek-flash", "casual", 50, 1, 2,
        1, 300, 1200, 180, 2450,
    )]


def test_insert_reply_stats_skips_non_whitelist_and_swallows_errors(monkeypatch, temp_db, logger):
    run(ea.insert_reply_stats(
        100, "999", 99999, "555", "m1", "m", "mid", "casual",
        0, 0, 0, False, ea.TokenUsage(), 10,
    ))
    assert run(_fetchall('SELECT * FROM "reply_stats"')) == []

    real_connect = aiosqlite.connect
    monkeypatch.setattr(aiosqlite, "connect", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("db down")))
    run(ea.insert_reply_stats(
        100, "999", GROUP, "555", "m1", "m", "mid", "casual",
        0, 0, 0, False, ea.TokenUsage(), 10,
    ))
    assert logger.contains("exception")
    monkeypatch.setattr(aiosqlite, "connect", real_connect)


# --------------------------------------------------------------------------
# _load_history_rows
# --------------------------------------------------------------------------
def _seed_chain(temp_db, count=5):
    for i in range(1, count + 1):
        run(ea.insert_message_to_db(
            f"m{i}", GROUP, 100 + i, "u1", "qqnick", "groupcard", f"c{i}"))


def test_load_history_excludes_current_and_bounds_by_id(temp_db):
    _seed_chain(temp_db)
    rows = run(ea._load_history_rows(GROUP, "m4", 10))
    assert [row[3] for row in rows] == ["c1", "c2", "c3"]
    # 升序：id 递增
    assert [row[4] for row in rows] == sorted(row[4] for row in rows)


def test_load_history_collided_message_id_uses_latest_id(temp_db):
    t_old = 100
    t_new = t_old + ea.MESSAGE_DEDUP_WINDOW + 10
    run(ea.insert_message_to_db("dup", GROUP, t_old, "u1", "qq", "grp", "old_dup"))
    run(ea.insert_message_to_db("m2", GROUP, t_new - 2, "u1", "qq", "grp", "recent_1"))
    run(ea.insert_message_to_db("m3", GROUP, t_new - 1, "u1", "qq", "grp", "recent_2"))
    run(ea.insert_message_to_db("dup", GROUP, t_new, "u1", "qq", "grp", "current_dup"))

    rows = run(ea._load_history_rows(GROUP, "dup", 10))
    assert [row[3] for row in rows] == ["old_dup", "recent_1", "recent_2"]
    after_rows = run(ea._load_rows_after(GROUP, "dup", _row_id("m2")))
    assert [row[3] for row in after_rows] == ["recent_2"]


def test_load_history_respects_limit(temp_db):
    _seed_chain(temp_db)
    rows = run(ea._load_history_rows(GROUP, "m5", 2))
    assert [row[3] for row in rows] == ["c3", "c4"]


def test_load_history_unknown_message_has_no_upper_bound(temp_db):
    _seed_chain(temp_db)
    rows = run(ea._load_history_rows(GROUP, "not-in-db", 10))
    assert [row[3] for row in rows] == ["c1", "c2", "c3", "c4", "c5"]


def test_load_history_joins_display_names(temp_db):
    _seed_chain(temp_db)
    rows = run(ea._load_history_rows(GROUP, "m3", 10))
    assert rows[0][1] == "qqnick"
    assert rows[0][2] == "groupcard"


def test_load_history_db_error_returns_empty(monkeypatch, temp_db, logger):
    real_connect = aiosqlite.connect
    monkeypatch.setattr(aiosqlite, "connect", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("x")))
    assert run(ea._load_history_rows(GROUP, "m1", 5)) == []
    assert logger.contains("exception")
    monkeypatch.setattr(aiosqlite, "connect", real_connect)


# --------------------------------------------------------------------------
# _load_rows_after
# --------------------------------------------------------------------------
def test_load_rows_after_incremental_and_bounded(temp_db):
    _seed_chain(temp_db)
    watermark = _row_id("m2")
    rows = run(ea._load_rows_after(GROUP, "m5", watermark))
    assert [row[3] for row in rows] == ["c3", "c4"]  # m5 自身排除


def test_load_rows_after_empty_when_watermark_is_latest(temp_db):
    _seed_chain(temp_db)
    rows = run(ea._load_rows_after(GROUP, "m5", _row_id("m4")))
    assert rows == []


def test_load_rows_after_db_error_returns_empty(monkeypatch, temp_db, logger):
    real_connect = aiosqlite.connect
    monkeypatch.setattr(aiosqlite, "connect", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("x")))
    assert run(ea._load_rows_after(GROUP, "m1", 0)) == []
    assert logger.contains("exception")
    monkeypatch.setattr(aiosqlite, "connect", real_connect)


# --------------------------------------------------------------------------
# _load_user_display_map
# --------------------------------------------------------------------------
def test_user_display_map_formats_card_and_nickname(temp_db):
    run(ea.insert_message_to_db("m1", GROUP, 100, "u1", "qqnick", "groupcard", "x"))
    run(ea.insert_message_to_db("m2", GROUP, 100, "u2", "samenick", "", "y"))
    mapping = run(ea._load_user_display_map(GROUP))
    assert mapping["u1"] == "groupcard（QQ昵称：qqnick）"
    assert mapping["u2"] == "samenick"


def test_user_display_map_db_error_returns_empty(monkeypatch, temp_db):
    real_connect = aiosqlite.connect
    monkeypatch.setattr(aiosqlite, "connect", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("x")))
    assert run(ea._load_user_display_map(GROUP)) == {}
    monkeypatch.setattr(aiosqlite, "connect", real_connect)


# --------------------------------------------------------------------------
# _format_history_text
# --------------------------------------------------------------------------
def _row(ts, qq, group, content, rowid):
    return (ts, qq, group, content, rowid)


def test_format_history_text_basic():
    rows = [_row(1_700_000_000, "qqnick", "groupcard", "hello", 1)]
    text = ea._format_history_text(rows, {})
    expected_time = datetime.datetime.fromtimestamp(1_700_000_000).strftime("%m-%d %H:%M")
    assert text == f"[{expected_time}] groupcard（QQ昵称：qqnick）: hello"


def test_format_history_text_same_name():
    rows = [_row(1_700_000_000, "same", "same", "hi", 1)]
    assert ea._format_history_text(rows, {}).endswith("same: hi")


def test_format_history_text_converts_reply_and_at():
    rows = [_row(1_700_000_000, "a", "a", "[引用回复(时间：1700000000，发言人：42)] [@42]", 1)]
    mapping = {"42": "张三"}
    text = ea._format_history_text(rows, mapping)
    assert "[引用回复(时间：" in text
    assert "发言人：张三" in text
    assert "[@张三]" in text


def test_format_history_text_preserves_invalid_timestamps():
    raw_reply = "[引用回复(时间：99999999999999999999，发言人：42)]"
    rows = [_row(99999999999999999999, "a", "a", raw_reply, 1)]
    text = ea._format_history_text(rows, {"42": "张三"})
    assert text == f"[99999999999999999999] a: {raw_reply}"


# --------------------------------------------------------------------------
# _format_reply_prefix
# --------------------------------------------------------------------------
def test_reply_prefix_plain():
    assert ea._format_reply_prefix("m", 3, 0, ea.SearchResult()) == "模型：m，记录：3\n"


def test_reply_prefix_with_image():
    assert ea._format_reply_prefix("m", 3, 2, ea.SearchResult()) == "模型：m，记录：3，图片：2\n"


def test_reply_prefix_with_search_count():
    prefix = ea._format_reply_prefix("m", 3, 0, ea.SearchResult(True, 5))
    assert prefix == "模型：m，记录：3，搜索：5\n"


def test_reply_prefix_with_search_false():
    prefix = ea._format_reply_prefix("m", 3, 0, ea.SearchResult(True, 0))
    assert prefix == "模型：m，记录：3，搜索：False\n"


def test_reply_prefix_hides_search_when_unknown():
    prefix = ea._format_reply_prefix("m", 3, 0, ea.SearchResult(None, None))
    assert "搜索" not in prefix


def test_reply_prefix_all_fields():
    prefix = ea._format_reply_prefix("m", 10, 1, ea.SearchResult(True, 4))
    assert prefix == "模型：m，记录：10，图片：1，搜索：4\n"
