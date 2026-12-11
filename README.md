# easy_QQBot
部署环境Debian13.3 x64  

基于**nonebot**+**napcat**实现
## 功能说明
- 一个 nonebot 插件，简单接入 AI 的 QQBot
- 具备简单的模型可选能力
- 具备一定的图片识别能力（需要模型支持）
- 具备联网搜索能力（支持模型原生搜索 + 可插拔第三方搜索：博查 AI / DeepSeek Search API）
- 依据对话频率和当前消息，由 AI 动态决定读取历史记录条数
- 自动统计每次回复的 Token 消耗（未缓存输入 / 缓存命中 / 输出）与耗时，存入同一 SQLite 数据库

---

## 对话示例

### 基础问答
```
用户 @机器人 今天天气怎么样
机器人 @用户 （ds-v4-flash，CAS）Waiting……
机器人 @用户
模型：ds-v4-flash，记录：35
抱歉，我无法获取实时天气信息，建议你查看天气预报APP。
```

### 切换模型（大写=严肃模式，小写=随性模式）
```
用户 @机器人 /A 解释一下什么是量子纠缠
机器人 @用户 （ds-v4-pro，SER）Waiting……
机器人 @用户
模型：ds-v4-pro，记录：42
量子纠缠是量子力学中的一种现象，指两个或多个粒子...
```

### 图片识别（需模型支持 vision）
```
用户 @机器人 [图片：一只猫]
机器人 @用户 （gemini-3-flash，CAS）Waiting……
机器人 @用户
模型：gemini-3-flash，记录：28，图片：1
这是一只橘猫，正趴在沙发上晒太阳，表情看起来很惬意。
```

### 原生搜索（模型自带搜索能力，如 Gemini / DeepSeek Anthropic 端点）
```
用户 @机器人 /b 2026年世界杯最新赛况
机器人 @用户 （gemini-3-flash，CAS）Waiting……
机器人 @用户
模型：gemini-3-flash，记录：30，搜索：3
根据最新信息，2026年世界杯小组赛...

用户 @机器人 今天有什么AI新闻
机器人 @用户 （ds-v4-flash，CAS）Waiting……
机器人 @用户
模型：ds-v4-flash，记录：30，搜索：2
今天的主要AI动态有……
```

### 第三方搜索（模型无搜索能力，启用博查 / DeepSeek 等第三方搜索兜底）
```
用户 @机器人 /a 最近有什么科技新闻
机器人 @用户 （ds-v4-pro，CAS）Waiting……
机器人 @用户
模型：ds-v4-pro，记录：38，搜索：5
最近科技圈主要有以下动态：
1. NVIDIA发布了新一代GPU...
2. 苹果宣布将在秋季推出...
```

### 引用回复 — 针对某条消息追问
```
群聊：
  张三：我昨天去了那家新开的川菜馆
  李四：味道怎么样
  张三：水煮鱼绝了，但辣度有点高
  用户 引用回复 张三的"水煮鱼绝了，但辣度有点高" + @机器人 有多辣，具体形容一下

机器人 @用户 （ds-v4-flash，CAS）Waiting……
机器人 @用户
模型：ds-v4-flash，记录：45
根据聊天记录，张三提到"辣度有点高"，考虑到川菜馆的辣度标准，
可能是比普通麻辣再高一个等级，一般人需要配两碗米饭的程度。
```

### 引用回复 — 追问图片内容
```
群聊：
  王五：[发了一张风景照]
  用户 引用回复 王五的风景照 + @机器人 这是哪里

机器人 @用户 （gemini-3-flash，CAS）Waiting……
机器人 @用户
模型：gemini-3-flash，记录：32，图片：1
从照片中的建筑风格和山峦轮廓来看，这很可能是云南丽江古城附近，
远处可以看到玉龙雪山。照片里的石板路和红灯笼也是丽江的典型特征。
```

---

## 回复格式说明

正式回复前缀格式为：`模型：{模型名}，记录：{上下文条数}[，图片：{n}][，搜索：{n或False}]`

- **记录**：始终显示，表示本次携带的历史消息条数
- **图片**：成功发送给模型的图片数量，包括当前消息及引用消息中的图片；没有成功读取的图片不计入
- **搜索**：原生或第三方搜索取得结果时显示数量；第三方搜索实际调用后仍没有结果（包括请求失败）时显示 `False`；无法确认搜索状态时不显示

| 场景 | 示例回复前缀 |
|------|-------------|
| 纯文字提问 | `模型：ds-v4-flash，记录：35` |
| 上传图片提问 | `模型：gemini-3-flash，记录：28，图片：1` |
| 触发搜索 | `模型：ds-v4-pro，记录：38，搜索：5` |
| OpenAI 原生搜索已开启但中转不返回次数 | `模型：openai-compatible，记录：38` |
| 图片+搜索 | `模型：gemini-3.1-pro，记录：22，图片：2，搜索：3` |

---

## 搭建说明

### napcat安装及配置
官方文档：https://napneko.github.io/guide/napcat  

运行`curl -o napcat.sh https://nclatest.znin.net/NapNeko/NapCat-Installer/main/script/install.sh && bash napcat.sh --docker n --cli y`  
参数解释：安装TUI-CLI、不使用docker  
安装完成后直接运行`napcat`进入可视化界面，配置QQ号，启用ws反代，设置地址、端口和token即可（这里需要和下面的nonebot一致）  
比如：`ws://127.0.0.1:8082/onebot/v11/ws`

### nonebot安装及配置
官方文档：https://nonebot.dev/docs/  

**安装说明**  
选一个文件夹作为安装文件夹  
安装虚拟环境:`python3 -m venv venv`  
激活虚拟环境：`source venv/bin/activate`  
安装：`pip install nb-cli nonebot2 nonebot-adapter-onebot`  
创建项目：`nb create`   
创建项目时候是可视化交互，选择**OneBot V11**协议；然后选择**Current project**，也就是当前目录，其他自行研究  

**配置说明**  
去到nonebot安装目录下，找到`.env`文件,在其中添加
```commandline
HOST=127.0.0.1
PORT=8082
ONEBOT_ACCESS_TOKEN="这里填你刚才在NapCat里写的那个13位以上的Token"
COMMAND_START=["/", ""]
```

### 插件安装及配置
额外安装依赖库  

`pip install "nonebot2[fastapi]" aiohttp aiosqlite`

将 **easy_ai.py** 放入 nonebot 的 **plugins** 文件夹，复制仓库中的 **config.toml.example** 为 **config.toml** 并放在与 `easy_ai.py` 相同的目录下，完成配置后执行 `nb run` 即可。

`easy_ai.py` 不包含内置业务配置，启动时仅读取同目录下的 `config.toml`。若文件不存在、语法有误、缺少任意配置项或存在非法配置值，会在启动阶段输出错误日志并终止启动（模型 `api_key` 为空不阻断启动，实际调用时由上游报错返回群内）。

#### 全部配置项（`config.toml`）

```toml
# ===== 基础配置 =====
ALLOWED_GROUPS = [12345678]         # 白名单群号列表（非空整数列表）
DB_PATH = "/qqbot/chat_history.db"  # SQLite 数据库文件路径
ENABLE_QUICK_ACK = true             # 收到提问后立刻回复 "Waiting……"

ENABLE_AI_HISTORY_DECISION = true   # AI 动态决定历史记录条数
DYNAMIC_HISTORY_MODEL = "default"   # 决定上下文条数所用的模型（对应 MODELS_CONFIG 键名）
DYNAMIC_HISTORY_TIMEOUT = 30        # 前置 AI 超时时间（秒）
AI_CHAT_TIMEOUT = 120               # 正式聊天中每次模型请求的超时时间（秒）
SEND_RETRY_TIMEOUT = 10             # 单条消息发送总超时（秒）：期间重试，超时判定失败
SEND_RETRY_INTERVAL = 2             # 发送失败后的重试间隔（秒）：须小于 SEND_RETRY_TIMEOUT
CONTEXT_CACHE_WINDOW = 3600         # 会话延续窗口（秒）：该时长内存在 bot 对话则延续会话并增量追加

IMAGE_BASE_DIR = ""                 # 图片缓存目录。同机部署留空；跨 Docker 填挂载路径
DEFAULT_MODE = "casual"             # 无前缀默认模式："serious"（严肃）或 "casual"（随性）

# ===== 第三方搜索配置 =====
ENABLE_THIRD_SEARCH = false         # 第三方搜索总开关，仅当模型无原生搜索时生效
THIRD_SEARCH_PROVIDER = "bocha"     # 当前启用的第三方搜索服务："bocha" 或 "deepseek"
THIRD_SEARCH_TIMEOUT = 30           # 第三方搜索请求超时时间（秒）
MAX_SEARCH_ROUNDS = 3               # 最大搜索轮数；开启第三方搜索时须大于 0

[THIRD_SEARCH_CONFIGS.bocha]        # 博查 AI (https://open.bocha.cn)
api_key = ""
api_url = "https://api.bocha.cn/v1/web-search"
default_count = 25
default_summary = true

[THIRD_SEARCH_CONFIGS.deepseek]     # DeepSeek 官方 Search API
api_key = ""
api_url = "https://api.deepseek.com/v1/tools/search"
default_count = 10
default_need_content = false
localization = ""

# ===== 模型配置 =====
[MODELS_CONFIG.default]             # 无前缀时的默认模型（必须存在）
api_key = ""                        # API 密钥
api_url = "https://api.deepseek.com/anthropic"  # API 端点地址
name = "ds-v4.1-flash"              # 显示名称（回复中展示）
api_type = "anthropic"              # API 格式："openai" / "anthropic" / "gemini"
model_id = "deepseek-flash"         # 实际传入 API 的 model 参数
vision = true                       # 是否支持图片识别
search = true                       # 是否自带联网搜索

# 可继续定义 [MODELS_CONFIG.A] / [MODELS_CONFIG.B] / [MODELS_CONFIG.C] 等
# /A 大写 = 严肃模式；/a 小写 = 随性模式，完整示例见 config.toml.example
```

| 配置项 | 说明 |
|--------|------|
| `ALLOWED_GROUPS` | 允许机器人响应的群号列表 |
| `DB_PATH` | SQLite 数据库路径；启动时自动创建缺失的上级目录，请确保机器人有写入权限 |
| `ENABLE_QUICK_ACK` | 是否先回复"Waiting……"提示，缓解等待焦虑 |
| `ENABLE_AI_HISTORY_DECISION` | 开启后由 AI 决定读取多少聊天记录；关闭后使用本地统计方式 |
| `DYNAMIC_HISTORY_MODEL` | 上述决策使用的模型，通常用最便宜的模型 |
| `DYNAMIC_HISTORY_TIMEOUT` | 前置决策AI超时秒数 |
| `AI_CHAT_TIMEOUT` | 正式聊天中每次模型请求的超时秒数，包括搜索后的后续请求 |
| `SEND_RETRY_TIMEOUT` | 单条消息发送总超时秒数：期间重试，超时判定失败（如敏感词被拦截） |
| `SEND_RETRY_INTERVAL` | 发送失败后的重试间隔秒数：须小于 `SEND_RETRY_TIMEOUT`，否则窗口内只会尝试一次 |
| `CONTEXT_CACHE_WINDOW` | 会话延续窗口秒数：该时长内存在 bot 对话则延续会话并增量追加，不重新决策 |
| `ENABLE_THIRD_SEARCH` | 第三方搜索总开关。仅模型 `search: false` 时生效，需同时在 `THIRD_SEARCH_CONFIGS` 中为当前服务填好 `api_key` |
| `THIRD_SEARCH_PROVIDER` | 当前启用的第三方搜索服务标识（如 `"bocha"`、`"deepseek"`） |
| `THIRD_SEARCH_CONFIGS` | 各第三方搜索服务的独立配置字典（含各自密钥、端点与默认参数，如博查的 `default_summary`、DeepSeek 的 `default_need_content` / `localization`） |
| `THIRD_SEARCH_TIMEOUT` | 第三方搜索超时秒数 |
| `MAX_SEARCH_ROUNDS` | 最大搜索轮数。AI 每轮可并行发起一次或多次搜索，轮次用尽后强制文本回复；开启第三方搜索时须大于 0 |
| `IMAGE_BASE_DIR` | 图片路径：同机留空；跨Docker填容器内挂载的绝对路径 |
| `DEFAULT_MODE` | 无 /A /a 前缀时的默认模式 |
| `MODELS_CONFIG.*.api_type` | `"openai"` 兼容绝大多数国产模型和中转站；`"anthropic"` 用于 Anthropic 兼容端点（DeepSeek 官方联网搜索走这里）；`"gemini"` 用于 Google Gemini |
| `MODELS_CONFIG.*.vision` | 开启后图片消息会转为 base64 传给模型 |
| `MODELS_CONFIG.*.search` | 模型自带搜索 → 传原生搜索参数；关闭且开启 `ENABLE_THIRD_SEARCH` → 走当前第三方搜索服务兜底 |

等待nonebot和napcat通信成功后，at对应qq即可触发ai回复。

**注意：挂载服务（systemctl）的时候需要留意虚拟环境，建议指定虚拟环境运行，本质还是 `nb run`**

---

## 测试

仓库自带 pytest 套件（`tests/`），不需要真实 nonebot 与网络：

```bash
python -m pytest
python -m coverage run -m pytest && python -m coverage report -m
```

覆盖消息解析、三种 API 协议、第三方搜索三条工作流、数据库与统计表不变量、高缓存会话、
发送/写库与事件入口。细节见 `EASY_AI_CODE_GUIDE.md` §5。
