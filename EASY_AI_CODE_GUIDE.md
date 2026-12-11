# `easy_ai.py` 代码与架构说明

> 本文用于快速索引 `easy_ai.py` 的源码结构、运行流程、数据约束、协议口径与测试范围。具体实现细节请直接阅读源码。

---

## 1. 定位与基本约定

`easy_ai.py` 是一个单文件 NoneBot2 + OneBot V11 群聊 AI 插件，职责包括：白名单群消息记录与连接同步、消息段解析与视觉附件处理、动态历史与会话缓存管理、多模型协议调用、原生/第三方联网搜索、正式回复发送与消耗统计。

基本约定：

- **代码与配置分离**：不引入项目内部包；所有运行配置由同目录 `config.toml`（基于标准库 `tomllib`）在启动阶段原子加载并强校验为不可变 `AppConfig` 实例，配置缺失或非法时抛出 `ConfigError` 终止启动；协议固定值、历史内部限制与快速回复模板位于源码内。
- **分层职责**：事件入口层负责触发判定、校验、发消息、写统计与异常回复；解析、搜索、协议与对话编排分别落在对应类与辅助函数中。
- **显式协议与搜索配置**：模型协议由 `MODELS_CONFIG[*]["api_type"]` 指定，第三方搜索服务由 `THIRD_SEARCH_PROVIDER` 与 `THIRD_SEARCH_CONFIGS` 指定，不做自动探测。

---

## 2. 源码结构与运行逻辑

### 2.1 源代码结构（从上到下）

```text
easy_ai.py
├─ 提示词与内部模板
│  ├─ SERIOUS_SYSTEM_PROMPT / CASUAL_SYSTEM_PROMPT / MODE_PROMPTS
│  ├─ QUICK_ACK_TEMPLATE / _build_quick_ack_msg() / _is_quick_ack_content()
│  └─ _bot_nickname
├─ 领域对象与异常
│  ├─ VisualAttachment / ParsedMessage / ResolvedVisual / _visual_placeholder_token()
│  ├─ SearchResult / TokenUsage / ModelReply / ModelSelection
│  ├─ PreparedModelRequest / ChatCompletion / GroupSession
│  └─ ConfigError / UnsupportedAPITypeError / ModelHTTPError
├─ 通用辅助函数
│  └─ _safe_nonneg_int() / _is_positive_number() / _format_timestamp() / _normalize_user_id() / _format_display_name() / _extract_event_nicknames()
├─ 第三方搜索提供方（可插拔）
│  ├─ SEARCH_TOOL_NAME / SEARCH_TOOL_DESCRIPTION / SEARCH_CONTENT_MAX_CHARS / SEARCH_TOTAL_MAX_CHARS / SEARCH_EXHAUSTED_SUFFIX
│  ├─ _has_api_key() / _clean_str_field() / _normalize_search_count() / _truncate_text() / _format_search_entries() / _post_search_json()
│  ├─ BochaSearchProvider / DeepSeekSearchProvider / SEARCH_PROVIDERS
│  └─ _get_active_search_provider() / _build_search_tool_spec() / _dispatch_web_search()
├─ 模型协议适配层
│  ├─ ANTHROPIC_VERSION / ANTHROPIC_MAX_TOKENS / ANTHROPIC_WEB_SEARCH_TOOL
│  ├─ _get_openai_message() / _get_gemini_content()
│  ├─ _enable_openai_native_search() / _parse_openai_native_search_response()
│  ├─ OpenAIProtocol / AnthropicProtocol / GeminiProtocol / PROTOCOLS
│  └─ _run_third_search_loop()
├─ 配置管理、HTTP 生命周期与 SQLite 仓储
│  ├─ _CONFIG_FILENAME / _TOML_KEY_MAP / _REQUIRED_CONFIG_KEYS / _MODEL_REQUIRED_FIELDS
│  ├─ AppConfig（from_dict / from_toml / validate / is_group_allowed）/ config / load_config()
│  ├─ driver / _http_session / init_http_session() / close_http_session() / get_http_session()
│  ├─ MESSAGE_DEDUP_WINDOW / ChatDatabase（init / close / insert_messages_batch / insert_message / insert_reply_stats / get_message_row_id / load_history_rows / load_rows_after / load_user_display_map / count_recent_messages）/ chat_db
│  ├─ startup() / shutdown()
│  └─ _format_history_lines() / _format_history_text() / _format_reply_prefix()
├─ 动态历史条数与连续对话会话
│  ├─ HISTORY_MIN_LIMIT / HISTORY_MAX_LIMIT / HISTORY_DEFAULT_LIMIT / SESSION_MAX_HISTORY
│  └─ _group_session / _get_group_session() / get_dynamic_history_length()
├─ OneBot 消息解析与视觉附件
│  ├─ OneBotMessageParser / parse_message_content() / extract_ai_content()
│  └─ _append_visual_notice() / _detect_image_format() / resolve_visual_attachment()
├─ QQ 发送与业务编排
│  ├─ _send_loop() / send_and_save()
│  └─ ChatService / chat_service
└─ 事件入口
   ├─ is_message_to_bot()
   ├─ sync_history_on_startup()
   ├─ record_handler / record_chat_history()
   └─ chat_handler / handle_ai_chat()
```

### 2.2 实际运行逻辑（从上到下）

```text
NoneBot 生命周期与事件
├─ 启动阶段：startup()
│  ├─ load_config()：读取同目录 config.toml、校验配置键与配置值后原子替换为不可变 AppConfig，失败抛 ConfigError 终止启动（模型 api_key 为空不阻断启动）
│  ├─ init_http_session()：创建插件级共享 aiohttp.ClientSession
│  └─ chat_db.init()：建立持久化 SQLite 连接（WAL + synchronous=NORMAL），建表与索引
├─ Bot 连接：sync_history_on_startup()
│  ├─ 获取机器人 QQ 昵称写入 _bot_nickname
│  └─ 遍历 config.allowed_groups 拉取近期群史 → 解析 → 跳过机器人自身快速回复 → chat_db.insert_messages_batch() 单事务落库
├─ 关闭阶段：shutdown()（关闭共享 HTTP 会话与持久化 SQLite 连接）
├─ 普通群消息：record_chat_history()（priority=1, block=False）
│  ├─ 非群聊或非白名单群 → 返回
│  ├─ is_message_to_bot() 为真 → 返回（交由 chat_handler 写入，不重复落库）
│  └─ parse_message_content() → chat_db.insert_message()
└─ 针对机器人的群消息：handle_ai_chat()（rule=is_message_to_bot, priority=50, block=True）
   ├─ 校验白名单 → 使用单一 OneBotMessageParser 实例解析存储文本并写入数据库（复用 get_msg 缓存）
   ├─ 检查是否存在手动 @ 机器人的消息段（has_at）；不存在则直接 finish()
   ├─ select_model()：按纯文本前缀选模型与严肃/随性模式
   ├─ 同一 OneBotMessageParser 实例解析 AI 富文本与视觉附件，仅从顶层首个非空 text 段去除模型前缀
   ├─ 空输入校验（回复“何意味”）与视觉能力校验
   ├─ config.enable_quick_ack 开启时发送快速回复（is_finish=False，不入库）
   ├─ chat_service.complete()
   │  ├─ 校验 selection.api_type ∈ PROTOCOLS
   │  ├─ resolve_visuals() → apply_visual_placeholders()
   │  ├─ build_prompts()
   │  │  ├─ 持 GroupSession.lock 读取并更新单群会话状态（窗口内且累计 <= SESSION_MAX_HISTORY 则延续；并发乱序时从快照切片且不回退水印）
   │  │  ├─ 延续：chat_db.load_rows_after() 按剩余上限 + 1 增量读取并仅格式化增量行；新对话：get_dynamic_history_length() → chat_db.load_history_rows()
   │  │  ├─ GroupSession.commit() 提交快照、已格式化前缀行、水印与 last_bot_ts，并返回本轮 is_cache_extended
   │  │  └─ 组装 system_prompt 与 final_prompt（有视觉时在历史之后插入视觉说明）
   │  ├─ build_model_request()：通过 PROTOCOLS[api_type] 组装请求与工具声明
   │  ├─ send_model_request()：发送首轮，按是否启用第三方搜索进入 _run_third_search_loop() 或 protocol.parse_reply()
   │  └─ 空正文兜底为“（模型API拒绝回复）”，记录耗时并返回 ChatCompletion
   ├─ chat_db.insert_reply_stats()：将本次正式回复的 Token 与耗时写入 reply_stats
   ├─ _format_reply_prefix() 拼接回复头 + 正文
   └─ send_and_save(is_finish=True, fallback_msg=...)：超时重发收口，失败改发带原因的备用提示，成功送达后入库并 finish()
```

---

## 3. 数据库表与写入约束

使用单一 SQLite 文件（`DB_PATH`）与 WAL 模式，包含四类表：

| 表名 | 键与索引 | 记录内容 |
|---|---|---|
| `user_info` | `PRIMARY KEY (user_id)` | QQ 昵称、全局最后发言时间戳 |
| `user_group_info` | `PRIMARY KEY (user_id, group_id)` | 群名片、该群最后发言时间戳 |
| `group_{group_id}` | `PRIMARY KEY (id)`、`idx_group_{id}_timestamp`、`idx_group_{id}_dedup (message_id, user_id, timestamp)` | 白名单群每条消息（表名仅来源于白名单群号） |
| `reply_stats` | `PRIMARY KEY (id)`、`idx_reply_stats_timestamp` | 每次正式 AI 回复一行：时间戳、`bot_id`、`group_id`、`user_id`、`trigger_message_id`、`model_name`、`model_id`、`mode`、`history_count`、`image_count`、`search_count`、`is_cache_extended`、`uncached_input_tokens`、`cached_input_tokens`、`output_tokens`、`duration_ms` |

核心约束：

- **持久连接与同事务写入**：`ChatDatabase` 维护单长连接（WAL + `synchronous=NORMAL`）与异步串行锁，并在 `shutdown()` 关闭；任意读写异常时安全回滚并重置连接，下次访问自动重连自愈。`insert_messages_batch()` / `insert_message()` 在同一事务内依次执行 `group_{id}` 的窗口去重写入（同 `message_id` 与 `user_id` 在 `MESSAGE_DEDUP_WINDOW` 内跳过重复记录，按 `total_changes` 差值返回实际写入条数）与 `user_info` / `user_group_info` 的单调时间戳 UPSERT（仅当写入时间戳不小于已有记录时更新）；异常回滚并只记日志不抛向事件层。启动同步按群单事务批量写入。
- **快速回复不入库**：`send_and_save()` 仅在 `is_finish=True` 且拿到 `message_id` 时写库；`sync_history_on_startup()` 同步群史时通过 `_is_quick_ack_content()` 跳过机器人自身发出的快速回复，判断规则直接绑定 `QUICK_ACK_TEMPLATE`。
- **`id` 顺序与上界**：历史查询（`chat_db.load_history_rows`）和增量追加（`chat_db.load_rows_after`）均以自增主键 `id` 为顺序和边界，上界限定为当前提问 `message_id` 对应的最新 `id`（严格小于该 `id`）。
- **`reply_stats` 口径**：仅记录正式 AI 回复（含第三方搜索多轮累计 Token），不包含前置动态历史模型（`get_dynamic_history_length`）的 Token，也不包含校验拦截或请求失败的调用；写入在 `complete()` 完成后、`send_and_save()` 之前执行，异常只记日志不阻断回复。

---

## 4. 关键设计细节

### 4.1 触发判定（`is_message_to_bot` 与 `has_at`）
- OneBot/NoneBot 提供的 `event.to_me` 在“图片或其他消息段位于 `@` 之前”等组合消息中可能无法识别 `@`。
- 因此 `is_message_to_bot()` 在 `event.to_me` 之外会遍历 `event.original_message` 检查 `seg.type == "at"`，并附带 `_bot_nickname` 文本检查；`record_chat_history()` 与 `chat_handler` 共用此规则以确保消息只写入数据库一次。
- `handle_ai_chat()` 在消息入库后通过 `has_at` 再次检查是否包含真正手动 `@` 机器人的消息段，纯引用或仅提及昵称的消息在入库后直接结束，不触发 AI 回复。这两层判定配合构成完整的触发逻辑，属于刻意设计。

### 4.2 会话缓存（`GroupSession`）
- 每群维护一个进程内 `GroupSession`，包含按群独立的 `asyncio.Lock`、基础历史行 `base_rows`、已格式化历史行 `formatted_lines`、`watermark_id` 与 `last_bot_ts`。
- 当会话处于 `CONTEXT_CACHE_WINDOW` 内且累计历史 `<= SESSION_MAX_HISTORY`（600）时，以增量方式追加 `id > watermark_id` 的新消息并仅格式化增量行，原有历史前缀保持不变；否则触发 `get_dynamic_history_length()`（经 `idx_group_{id}_timestamp` 索引单行聚合统计，区间 50～300，默认 80）开启新会话。
- `build_prompts()` 在持有 `GroupSession.lock` 期间完成延续判定、历史读取与 `commit()`，并将本轮 `is_cache_extended` 作为返回值直接传递给 `complete()`；若并发请求乱序进入（`watermark_id >= trigger_id`），直接从已有快照截取严格早于 `trigger_id` 的历史而不回退会话水印。
- 视觉附件提示位于 `final_prompt` 的历史区块之后、当前提问之前，`system_prompt` 与历史区块前缀不随视觉附件变化。

### 4.3 三协议与第三方搜索

| 协议 | 关键行为与 Token 口径 |
|---|---|
| `OpenAIProtocol` | 原生搜索按 `model_id` 适配 GLM / Moonshot / 通用参数；`prompt_tokens` 含缓存（优先读 DeepSeek `prompt_cache_hit/miss_tokens`，其次 `prompt_tokens_details.cached_tokens`）；`completion_tokens` 含思考 Token；第三方 `tool_calls` 外层协议畸形时直接抛 `ValueError` |
| `AnthropicProtocol` | 正式请求传 `max_tokens=65536` 且不关闭思考，前置 AI 传 `max_tokens=256` 并显式关闭思考；正文仅拼接 `type=="text"` 块；原生搜索使用 `web_search_20260209` 并读 `usage.server_tool_use.web_search_requests`；`input_tokens` 不含缓存，故未缓存输入为 `input_tokens + cache_creation_input_tokens` |
| `GeminiProtocol` | 正文从后向前取最后一个非空且 `thought` 不为 `True` 的 `text`；原生搜索用 `googleSearch` 并读 `groundingMetadata`；`promptTokenCount` 含缓存、工具注入在 `toolUsePromptTokenCount`、思考在 `thoughtsTokenCount`（并入输出）；第三方搜索原样回填模型 `content`（保留 `thoughtSignature`）并回填 `functionCall.id` |

- **可插拔第三方搜索**：`SEARCH_PROVIDERS` 内置 `bocha`（`BochaSearchProvider`）与 `deepseek`（`DeepSeekSearchProvider`，端点 `/v1/tools/search`，提取标题、链接、来源、时间、摘要、概要与正文）。每个提供方在 `THIRD_SEARCH_CONFIGS` 中独立维护自身参数与工具参数 schema，由各模型协议的 `build_tool_spec()` 包装为对应协议的工具声明；单条正文与单次搜索输出分别以 `SEARCH_CONTENT_MAX_CHARS` 和 `SEARCH_TOTAL_MAX_CHARS` 为字符上限截断。
- 第三方搜索仅在模型 `search=False`、`ENABLE_THIRD_SEARCH=True`、`MAX_SEARCH_ROUNDS > 0` 且当前提供方已配置非空 `api_key` 时生效；原生搜索优先。同轮多个 `web_search` 调用通过 `asyncio.gather` 并发执行并按原序回填；末轮保持 `system` / `systemInstruction` 不变，将 `SEARCH_EXHAUSTED_SUFFIX` 附加在末轮工具结果尾部（Anthropic 保留 `tools` 并传 `tool_choice={"type": "none"}`，Gemini 保留 `tools` 并传 `toolConfig.functionCallingConfig.mode="NONE"`，OpenAI 不传 `tools`）。
- `SearchResult.prefix_value()`：正数显示 `搜索：N`；确认搜过且结果为 0 显示 `搜索：False`；未搜或无可核实信息时不显示。

### 4.4 消息解析、视觉与异常策略
- `OneBotMessageParser`：存储与 AI 共用 `_render_common_segment()` 与未知段 `[seg_type]` 兜底；引用仅展开一层；模型前缀仅从顶层首个非空 `text` 段移除，不修改引用内容。
- 视觉附件：仅结构化 `image` 段进入视觉列表，校验文件体积不超过 `MAX_VISUAL_FILE_BYTES`（20 MB）后读取前 64 字节文件头判断真实格式（仅 JPEG / PNG / WebP 转 Base64 发送），失败、超限或不支持格式只在原占位标签追加说明。
- 发送与异常：`_send_loop()` 按 `SEND_RETRY_INTERVAL` 重试并受 `SEND_RETRY_TIMEOUT` 收口，正式回复彻底失败时改发带最后异常文本的备用提示；`FinishedException` 必须重抛；预期失败（非 200、超时、重试）记 `warning`，非预期深层异常记 `logger.exception`。

---

## 5. 测试与回归检查

`tests/` 通过 `tests/conftest.py` 注入最小 NoneBot 桩，不依赖真实框架与网络：

```bash
python -m py_compile easy_ai.py
git diff --check
python -m pytest
python -m coverage run -m pytest && python -m coverage report -m easy_ai.py
```

覆盖率目标：`easy_ai.py` 语句覆盖率 ≥99%（未覆盖行仅含 `finish()` 之后不可达的防御 `return` 等极少数行）。

| 测试文件 | 覆盖范围 |
|---|---|
| `test_domain_objects.py` | 领域对象、`TokenUsage`、`QUICK_ACK_TEMPLATE` 绑定、异常 |
| `test_reply_parsing.py` | 三协议正文提取、原生搜索解析、Token 统计口径 |
| `test_image_resolution.py` | 文件头格式识别、路径策略、Base64 读取与占位说明 |
| `test_message_parser.py` | 存储/AI 解析、一层引用、顶层前缀移除 |
| `test_search.py` | `BochaSearchProvider`、`DeepSeekSearchProvider`、工具 schema 与统一分发 |
| `test_third_search_workflows.py` | `_run_third_search_loop`、三协议工具执行、并发搜索与多轮 Token 累计 |
| `test_model_request.py` | 三协议请求组装、OpenAI 原生搜索、第三方搜索工具切换 |
| `test_cache_session.py` | `GroupSession` 新对话/延续、600 条上限、前缀与视觉提示位置、并发与群隔离 |
| `test_dynamic_history.py` | 固定算法、前置 AI 三协议、时间分桶与异常回退 |
| `test_database.py` | 建表、聊天三表与 `reply_stats` 写入、历史查询与回复头 |
| `test_send_and_save.py` | 重发收口、备用提示、快速回复不入库 |
| `test_select_model.py` | 模型前缀选择、`is_message_to_bot` |
| `test_chat_service.py` | `ChatService.complete` 端到端（含耗时、Token 与分流） |
| `test_handlers.py` | 启动同步（过滤快速回复）、被动记录、`handle_ai_chat` 与统计落库 |
| `test_config_lifecycle.py` | `AppConfig` 从 `config.toml` 加载与强校验、示例配置校验、启动/关闭生命周期与 HTTP 会话 |
