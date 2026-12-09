# `easy_ai.py` 架构与维护索引

> 定位：只记录**模块索引、调用链、核心不变量与易踩的隐性约定**；函数实现细节与配置项注释请直接看 `easy_ai.py`。
> 最后同步：2026-12-10（Asia/Shanghai）。

---

## 1. 定位与硬约束

`easy_ai.py` 是单文件 NoneBot2 + OneBot V11 群聊 AI 插件，遵循：

- **单文件部署**：不拆内部包；顶部 `# 配置区域` 供部署时用本地 `pz.py` 整块覆盖，协议固定值、历史内部限制、快速回复模板均放在配置区之外。
- **职责分层**：Handler 只做触发校验、发消息、写统计与异常兜底；协议/解析/编排下沉到辅助函数、`OneBotMessageParser` 与 `ChatService`。
- **显式协议**：模型协议由 `MODELS_CONFIG[*]["api_type"]`（`openai` / `anthropic` / `gemini`）显式指定，不做自动探测。

---

## 2. 模块索引与调用链

### 2.1 代码分区速查（按文件顺序）

| 分区 | 核心对象 / 函数 | 职责 |
|---|---|---|
| 配置与提示词 | `MODELS_CONFIG`、`SERIOUS/CASUAL_SYSTEM_PROMPT`、`QUICK_ACK_TEMPLATE` / `_build_quick_ack_msg` / `_is_quick_ack_content` | 部署配置、双模式提示词、快速回复模板（发送与同步过滤共用） |
| 领域对象与异常 | `VisualAttachment`、`ParsedMessage`、`ResolvedVisual`、`SearchResult`、`TokenUsage`、`ModelReply`、`ModelSelection`、`PreparedModelRequest`、`ChatCompletion`、`UnsupportedAPITypeError`、`ModelHTTPError` | 结构化传递解析、搜索、Token 与编排结果 |
| 协议与回包解析 | `ANTHROPIC_*` 常量、`_extract_api_reply_text`、`_extract_token_usage`、`_enable_openai_native_search`、`_parse_openai_native_search_response` | 正文提取（过滤思维链）、三协议 Token 统计、OpenAI 原生搜索适配 |
| 生命周期与建表 | `init/close/get_http_session`、`validate_configuration`、`init_db` | 共享 `aiohttp` 会话、启动配置检查（只告警不阻断）、WAL 建表 |
| 动态历史决策 | `HISTORY_*` / `SESSION_MAX_HISTORY` 常量、`get_dynamic_history_length` | 新对话时按活跃度（本地算法或前置 AI）决定拉取条数（50～300，默认 80） |
| OneBot 解析 | `OneBotMessageParser`、`parse_message_content`、`extract_ai_content` | 同一入口输出数据库存储文本或 AI 富文本 + 视觉附件 |
| 发送与写库 | `_send_loop`、`send_and_save`、`insert_message_to_db`、`insert_reply_stats` | 重发收口 + 备用提示、聊天记录写库、单次回复消耗统计写库 |
| 视觉附件 | `_detect_image_format`、`resolve_visual_attachment` | 按 64 字节文件头识别真实格式，仅 JPEG/PNG/WebP 转 Base64 |
| 第三方博查搜索 | `THIRD_SEARCH_TOOL*`、`SEARCH_EXHAUSTED_SUFFIX`、`bocha_search`、`_bocha_from_tool_input`、三条 `_execute_*` / `_run_*_third_search_workflow` | 模型无原生搜索时的兜底工具调用、同轮并发查询与末轮强制纯文本回答 |
| 历史与高缓存会话 | `_load_history_rows`、`_group_session`、`_should_extend_conversation`、`_load_rows_after`、`_format_history_text`、`_format_reply_prefix` | `rowid` 有界查询、固定前缀 + 增量追加、昵称格式化与回复头 |
| 业务编排 | `ChatService`（`select_model` → `resolve_visuals` → `build_prompts` → `build_model_request` → `send_model_request` → `complete`） | 串联一次完整对话，不直接发 QQ 或写库 |
| 事件入口 | `is_message_to_bot`、`sync_history_on_startup`、`record_chat_history`、`handle_ai_chat` | 启动同步、被动记录、处理 `@` 提问与统一异常回复 |

### 2.2 主调用链

```text
启动/关闭：init_http_session → validate_configuration → init_db ／ close_http_session
Bot 连接：sync_history_on_startup → 解析（跳过机器人自身快速回复）→ insert_message_to_db
普通群消息：record_chat_history（priority=1）→ is_message_to_bot 为真跳过 → insert_message_to_db
@ 提问：handle_ai_chat（priority=50, block=True）
  ├─ 先存触发消息 → 无手动 @ 直接 finish()
  ├─ select_model() → extract_ai_content(prefix_to_remove=...) → 空输入 / 视觉能力校验
  ├─ 可选发送快速回复（is_finish=False，不入库）
  ├─ chat_service.complete()（解析视觉 → 会话延续/新对话组提示词 → 组包发送 → 多轮搜索/回包解析 → 计耗时）
  ├─ insert_reply_stats()（写本次回复 Token/耗时统计）
  └─ _format_reply_prefix() → send_and_save(is_finish=True, fallback_msg=...)
```

---

## 3. 数据库表与写入不变量

WAL 模式（`PRAGMA journal_mode=WAL`），单 SQLite 文件包含四类表：

| 表名 | 主键 / 索引 | 用途 |
|---|---|---|
| `user_info` | `PK(user_id)` | QQ 昵称与全局最后发言时间 |
| `user_group_info` | `PK(user_id, group_id)` | 群名片与群内最后发言时间 |
| `group_{group_id}` | `UNIQUE(message_id)`、`idx_group_{id}_timestamp` | 白名单群聊天记录（表名只来自白名单） |
| `reply_stats` | `PK(id)`、`idx_reply_stats_timestamp` | 每次正式 AI 回复一行：时间、`bot_id`、`group_id`、`user_id`、`trigger_message_id`、`model_name/id`、`mode`、历史/图片/搜索数、`is_cache_extended`、三类 Token 与 `duration_ms` |

关键不变量：

1. **三表同事务**：`insert_message_to_db()` 在同一连接与事务内依次写 `group_{id}`（`INSERT OR IGNORE`）、UPSERT `user_info` 与 `user_group_info`；异常只记日志不中断消息流。
2. **快速回复永不入库**：`send_and_save()` 仅在 `is_finish=True` 且拿到 `message_id` 时写库；`sync_history_on_startup()` 也会用 `_is_quick_ack_content()` 跳过机器人自己发出的快速回复，防止重启同步回灌，且判定与 `QUICK_ACK_TEMPLATE` 绑定。
3. **`rowid` 顺序与上界**：历史查询和增量追加一律按 `rowid`（入库顺序）而非时间戳；上界固定为本次提问自身的 `rowid`（并排除自身 `message_id`），保证当前提问既不重复进历史，也不会被并发新消息跳过而在下一轮漏掉。
4. **统计独立容错**：`insert_reply_stats()` 在 `complete()` 成功后、`send_and_save()` 之前写入（即使 QQ 发送超时，API 消耗也如实落库），写库异常只记日志不阻断回复。

---

## 4. 核心机制与易踩坑点

### 4.1 高缓存会话（`_group_session`）
- 窗口 `CONTEXT_CACHE_WINDOW` 内且累计历史 `<= SESSION_MAX_HISTORY`（默认 600）时走延续会话，只把 `rowid > watermark_rowid` 的增量永久追加到 `base_rows`，保持历史前缀逐 token 一致以命中 Prompt Cache；超窗口或超 600 条则重新走 `get_dynamic_history_length()` 开启新对话。
- `last_bot_ts` 必须在会话状态提交**之后**更新，避免并发请求把尚未完成的新对话误判为延续会话。
- 带图提问时的 `[系统重要提示：...]` 放在 `final_prompt` 历史分隔线**之后**而非 `system_prompt` 末尾，避免发图打断同会话缓存前缀。
- 进程内状态，重启即回到新对话。

### 4.2 三协议差异与 Token 统计口径

| 协议 | 正文 / 思维链 | 搜索与工具要点 | Token 口径（统一归并为未缓存输入 / 缓存命中 / 输出含思考） |
|---|---|---|---|
| `openai` | `choices[0].message.content` | 原生搜索按 `model_id` 适配（GLM / Moonshot / 通用）；第三方用 `tool_calls` + `role="tool"` | `prompt_tokens` 含缓存（优先读 DeepSeek `prompt_cache_hit/miss_tokens`，否则读 `prompt_tokens_details.cached_tokens`）；`completion_tokens` 已含思考 |
| `anthropic` | 只拼接 `type=="text"` 块，跳过 `thinking` | `max_tokens=65536` 防思考挤掉正文；前置 AI 显式关 `thinking`；原生搜索用 `web_search_20260209`（查 `usage.server_tool_use.web_search_requests`）；第三方原样回填 assistant `content[]` | `input_tokens` **不含**缓存 → `未缓存 = input_tokens + cache_creation_input_tokens`，`缓存命中 = cache_read_input_tokens`，`output_tokens` 已含思考 |
| `gemini` | 从后向前取最后一个非空且非 `thought` 的 `text` | 原生搜索 `googleSearch`（读 `groundingMetadata`）；第三方**必须原样回填整个 `model_content`（保留 `thoughtSignature`）及 `functionCall.id`** | `promptTokenCount` 含缓存、`toolUsePromptTokenCount` 另计未缓存输入、`thoughtsTokenCount` 单独计 → `未缓存 = max(0, prompt - cached) + toolUsePrompt`，`输出 = candidates + thoughts` |

- 第三方搜索启用需同时满足：`search=False`、`ENABLE_THIRD_SEARCH=True`、`THIRD_SEARCH_API_KEY` 非空、`MAX_SEARCH_ROUNDS > 0`；原生搜索优先。
- 三条第三方工作流同轮多 `web_search` 均通过 `asyncio.gather` 并发查博查并保持返回顺序，多轮 Token 累加到单次 `ModelReply.usage`；末轮移除工具并追加 `SEARCH_EXHAUSTED_SUFFIX`。
- `SearchResult.prefix_value()`：可核实正数显示 `搜索：N`；确认搜过但全部 0 条显示 `搜索：False`；未搜或中转无可核实信息则隐藏。

### 4.3 消息解析、视觉与事件入口
- `OneBotMessageParser`：引用仅展开一层，避免套娃；模型前缀只在顶层首个非空 `text` 段剥离，不碰引用内容；三处渲染分支都保留未知段 `[seg_type]` 兜底。
- 视觉：仅结构化 `image` 段进入视觉列表，按 64 字节文件头判断真实格式（仅 JPEG/PNG/WebP 发送），失败或不支持格式只把原因写回原标签占位，不中断文字提问。
- 触发判定：`is_message_to_bot()` 在 `event.to_me` 之外扫描 `original_message` 的 `at` 段，兜底“图片在前 `@` 在后”导致 OneBot `to_me` 失效的场景；`handle_ai_chat()` 再以 `has_at` 过滤纯引用不回复。
- 发送与异常：`_send_loop` 按 `SEND_RETRY_INTERVAL` 重试并由 `SEND_RETRY_TIMEOUT` 收口，正式回复失败改发带原始原因的备用提示；`FinishedException` 必须重抛；预期失败（非 200、超时、重试）用 `warning`，非预期深层异常用 `logger.exception`。

---

## 5. 扩展速查

| 改动类型 | 必改位置 |
|---|---|
| 新增 OneBot 消息段 | `_render_storage_segment`、`_render_ai_segment`、`_render_quoted_ai_segment`（三处保留 `else` 兜底） |
| 新增 OpenAI 原生搜索厂商 | `_enable_openai_native_search`、`_parse_openai_native_search_response` |
| 新增正式模型协议 | `ModelSelection.api_url`、`build_model_request`、`send_model_request`、`_extract_api_reply_text`、**`_extract_token_usage`**、**`get_dynamic_history_length`**、`validate_configuration`（切勿漏掉后三项） |
| 更换第三方搜索服务 | 仅替换 `bocha_search()` 并保持 `(格式化文本, 结果数, 是否成功)` 返回契约 |

---

## 6. 测试与回归检查

`tests/` 通过 `tests/conftest.py` 注入最小 NoneBot 桩，无需真实框架与网络即可运行：

```bash
python -m py_compile easy_ai.py pz.py
git diff --check
python -m pytest
python -m coverage run -m pytest && python -m coverage report -m easy_ai.py
```

覆盖率目标：`easy_ai.py` 语句覆盖率 **≥99%**（仅剩 `finish()` 后不可达的防御 `return` 等极少数行）。

| 测试文件 | 覆盖模块 |
|---|---|
| `test_domain_objects.py` | 领域对象、`TokenUsage`、`QUICK_ACK_TEMPLATE` 绑定、异常 |
| `test_reply_parsing.py` | 正文提取、原生搜索解析、三协议 `_extract_token_usage` |
| `test_image_resolution.py` | 文件头格式识别、路径策略、Base64 读取与占位说明 |
| `test_message_parser.py` | 存储/AI 双分支解析、一层引用、顶层前缀剥离 |
| `test_search.py` | `freshness` 校验、`bocha_search`、`_bocha_from_tool_input` |
| `test_third_search_workflows.py` | 三条第三方搜索工作流、多轮 Token 累计、同轮并发查询 |
| `test_model_request.py` | 三协议请求组装、OpenAI 原生搜索参数 |
| `test_cache_session.py` | 新对话/延续、600 条上限、前缀与视觉提示位置、群隔离 |
| `test_dynamic_history.py` | 固定算法、前置 AI 三协议、时间分桶与异常回退 |
| `test_database.py` | 建表、聊天三表不变量、`reply_stats` 写入、历史查询与回复头 |
| `test_send_and_save.py` | 重发收口、备用提示、快速回复不入库 |
| `test_select_model.py` | 模型前缀选择、`is_message_to_bot` |
| `test_chat_service.py` | `ChatService.complete` 端到端（含耗时、Token 与分流） |
| `test_handlers.py` | 启动同步（过滤快速回复）、被动记录、`handle_ai_chat` 全链路与统计落库 |
| `test_config_lifecycle.py` | 启动配置检查、HTTP 会话生命周期 |
