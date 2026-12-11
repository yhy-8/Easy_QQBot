"""AppConfig 原子加载与强校验、启动/关闭生命周期与 HTTP 会话。"""

from __future__ import annotations

import dataclasses
from pathlib import Path

import aiohttp
import aiosqlite
import pytest

import easy_ai as ea
from conftest import REPO_ROOT, run


def _example_toml_text() -> str:
    return (REPO_ROOT / "config.toml.example").read_text(encoding="utf-8")


def _errors(logger):
    return [m for level, m in logger.records if level == "error"]


def _warnings(logger):
    return [m for level, m in logger.records if level == "warning"]


# --------------------------------------------------------------------------
# AppConfig.from_toml / load_config / startup / shutdown
# --------------------------------------------------------------------------
def test_load_config_missing_file_raises_without_mutating_live_config(tmp_path, monkeypatch, logger):
    plugin_dir = tmp_path / "plugins"
    plugin_dir.mkdir()
    monkeypatch.setattr(ea, "__file__", str(plugin_dir / "easy_ai.py"))
    before = ea.config

    with pytest.raises(ea.ConfigError, match="未找到配置文件"):
        ea.load_config()
    assert ea.config is before
    assert any("未找到配置文件" in m for m in _errors(logger))


def test_load_config_reads_sibling_config_toml(tmp_path, monkeypatch):
    plugin_dir = tmp_path / "plugins"
    plugin_dir.mkdir()
    monkeypatch.setattr(ea, "__file__", str(plugin_dir / "easy_ai.py"))
    cfg_file = plugin_dir / "config.toml"
    cfg_file.write_text(
        _example_toml_text().replace("ALLOWED_GROUPS = [12345678]", "ALLOWED_GROUPS = [111, 222]"),
        encoding="utf-8",
    )

    loaded = ea.load_config()
    assert loaded is ea.config
    assert ea.config.allowed_groups == (111, 222)
    assert ea.config.is_group_allowed(111) is True
    assert ea.config.is_group_allowed(999) is False


def test_load_config_decode_and_io_errors_raise(tmp_path, monkeypatch):
    bad = tmp_path / "bad.toml"
    bad.write_text("ALLOWED_GROUPS = [unclosed\n", encoding="utf-8")
    with pytest.raises(ea.ConfigError, match="读取或解析配置文件失败"):
        ea.load_config(bad)

    unreadable = tmp_path / "unreadable.toml"
    unreadable.write_text(_example_toml_text(), encoding="utf-8")
    orig_open = Path.open

    def broken_open(self, *args, **kwargs):
        if self == unreadable:
            raise OSError("permission denied")
        return orig_open(self, *args, **kwargs)

    monkeypatch.setattr(Path, "open", broken_open)
    with pytest.raises(ea.ConfigError, match="permission denied"):
        ea.load_config(unreadable)


def test_load_config_missing_and_unknown_keys_raise(tmp_path):
    partial = tmp_path / "partial.toml"
    partial.write_text('ALLOWED_GROUPS = [123]\nEXTRA_BAD_KEY = true\n', encoding="utf-8")
    with pytest.raises(ea.ConfigError) as exc_info:
        ea.load_config(partial)
    msg = str(exc_info.value)
    assert "缺少必填配置项" in msg and "DB_PATH" in msg
    assert "未识别的配置项" in msg and "EXTRA_BAD_KEY" in msg


def test_example_toml_loads_and_validates_cleanly(logger):
    example_path = REPO_ROOT / "config.toml.example"
    loaded = ea.load_config(example_path)
    assert isinstance(loaded, ea.AppConfig)
    assert _errors(logger) == []
    assert _warnings(logger) == []


def test_startup_and_shutdown_lifecycle(tmp_path, monkeypatch):
    plugin_dir = tmp_path / "plugins"
    plugin_dir.mkdir()
    monkeypatch.setattr(ea, "__file__", str(plugin_dir / "easy_ai.py"))
    db_path = tmp_path / "nested" / "startup.db"
    cfg_file = plugin_dir / "config.toml"
    cfg_file.write_text(
        _example_toml_text()
        .replace("ALLOWED_GROUPS = [12345678]", "ALLOWED_GROUPS = [88888]")
        .replace('DB_PATH = "/qqbot/chat_history.db"', f'DB_PATH = "{db_path.as_posix()}"'),
        encoding="utf-8",
    )

    async def scenario():
        await ea.startup()
        assert ea.config.allowed_groups == (88888,)
        assert ea._http_session is not None and not ea._http_session.closed
        assert ea.chat_db._conn is not None
        async with aiosqlite.connect(db_path) as db:
            async with db.execute("SELECT name FROM sqlite_master WHERE type='table'") as cur:
                tables = {row[0] for row in await cur.fetchall()}
        assert "group_88888" in tables

        await ea.shutdown()
        assert ea._http_session is None
        assert ea.chat_db._conn is None

    run(scenario())


def test_startup_aborts_atomically_before_creating_http_or_db_on_invalid_config(tmp_path, monkeypatch):
    plugin_dir = tmp_path / "plugins"
    plugin_dir.mkdir()
    monkeypatch.setattr(ea, "__file__", str(plugin_dir / "easy_ai.py"))
    db_path = tmp_path / "should_not_exist.db"
    cfg_file = plugin_dir / "config.toml"
    cfg_file.write_text(
        _example_toml_text()
        .replace("ALLOWED_GROUPS = [12345678]", "ALLOWED_GROUPS = []")
        .replace('DB_PATH = "/qqbot/chat_history.db"', f'DB_PATH = "{db_path.as_posix()}"'),
        encoding="utf-8",
    )
    before = ea.config

    with pytest.raises(ea.ConfigError, match="ALLOWED_GROUPS"):
        run(ea.startup())
    assert ea.config is before
    assert ea._http_session is None
    assert ea.chat_db._conn is None
    assert not db_path.exists()


# --------------------------------------------------------------------------
# AppConfig.validate
# --------------------------------------------------------------------------
def test_valid_configuration_is_quiet(logger):
    ea.config.validate()
    assert _errors(logger) == []
    assert _warnings(logger) == []


@pytest.mark.parametrize(
    "attr,value,expected",
    [
        ("allowed_groups", (), "ALLOWED_GROUPS"),
        ("allowed_groups", ("12345",), "ALLOWED_GROUPS"),
        ("allowed_groups", (True,), "ALLOWED_GROUPS"),
        ("db_path", "   ", "DB_PATH"),
        ("default_mode", "weird", "DEFAULT_MODE"),
        ("image_base_dir", 123, "IMAGE_BASE_DIR"),
        ("enable_quick_ack", "true", "ENABLE_QUICK_ACK"),
        ("ai_chat_timeout", 0, "AI_CHAT_TIMEOUT"),
        ("ai_chat_timeout", True, "AI_CHAT_TIMEOUT"),
        ("send_retry_interval", 10, "SEND_RETRY_INTERVAL 必须小于 SEND_RETRY_TIMEOUT"),
        ("context_cache_window", -1, "CONTEXT_CACHE_WINDOW"),
        ("max_search_rounds", "3", "MAX_SEARCH_ROUNDS"),
        ("dynamic_history_model", "not-there", "DYNAMIC_HISTORY_MODEL"),
        ("third_search_configs", "bad", "THIRD_SEARCH_CONFIGS"),
    ],
)
def test_validate_rejects_invalid_fields(logger, attr, value, expected):
    bad_cfg = dataclasses.replace(ea.config, **{attr: value})
    with pytest.raises(ea.ConfigError, match=expected):
        bad_cfg.validate()
    assert any(expected in m for m in _errors(logger))


def test_validate_rejects_invalid_models():
    with pytest.raises(ea.ConfigError, match="包含 default 模型"):
        dataclasses.replace(ea.config, models_config={}).validate()

    with pytest.raises(ea.ConfigError, match="MODELS_CONFIG.default 必须为表结构"):
        dataclasses.replace(ea.config, models_config={"default": "not-a-dict"}).validate()

    with pytest.raises(ea.ConfigError, match="缺少配置字段: search, vision"):
        dataclasses.replace(ea.config, models_config={"default": {
            "api_key": "", "api_url": "u", "name": "n", "api_type": "openai", "model_id": "m",
        }}).validate()

    with pytest.raises(ea.ConfigError, match="未知 api_type"):
        dataclasses.replace(ea.config, models_config={"default": {
            "api_key": "", "api_url": "u", "name": "n",
            "api_type": "mystery", "model_id": "m", "vision": False, "search": False,
        }}).validate()


def test_validate_allows_empty_model_api_key():
    assert ea.config.models_config["default"]["api_key"] == ""
    ea.config.validate()


def test_validate_rejects_invalid_third_search():
    with pytest.raises(ea.ConfigError) as exc_info:
        dataclasses.replace(
            ea.config,
            enable_third_search=True,
            max_search_rounds=0,
            third_search_provider="unregistered",
        ).validate()
    assert "MAX_SEARCH_ROUNDS" in str(exc_info.value)
    assert "未注册" in str(exc_info.value)

    with pytest.raises(ea.ConfigError, match="缺少配置或 api_key"):
        dataclasses.replace(
            ea.config,
            enable_third_search=True,
            max_search_rounds=3,
            third_search_provider="deepseek",
            third_search_configs={"deepseek": {"api_key": "   "}},
        ).validate()

    with pytest.raises(ea.ConfigError, match="default_count"):
        dataclasses.replace(
            ea.config,
            enable_third_search=True,
            max_search_rounds=3,
            third_search_provider="deepseek",
            third_search_configs={"deepseek": {"api_key": "dk", "default_count": 999}},
        ).validate()


# --------------------------------------------------------------------------
# HTTP 会话
# --------------------------------------------------------------------------
def test_lazy_session_is_reused_and_closed():
    async def scenario():
        session = await ea.get_http_session()
        assert isinstance(session, aiohttp.ClientSession)
        assert await ea.get_http_session() is session
        await ea.close_http_session()
        assert ea._http_session is None

    run(scenario())


def test_init_and_shutdown_lifecycle():
    async def scenario():
        await ea.init_http_session()
        assert ea._http_session is not None
        await ea.init_http_session()  # 已存在时不重建
        assert not ea._http_session.closed
        await ea.close_http_session()
        assert ea._http_session is None
        await ea.close_http_session()  # 幂等

    run(scenario())


def test_get_http_session_recreates_after_close():
    async def scenario():
        first = await ea.get_http_session()
        await ea.close_http_session()
        second = await ea.get_http_session()
        assert second is not first
        assert not second.closed
        await ea.close_http_session()

    run(scenario())
