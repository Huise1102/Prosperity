# *Harness 方案：本地 Ollama + AutoDL vLLM + 云端 API 三栈可切换的 Agent Harness（v1）*

> **一句话定位**：一个仓库交付的前后端 harness —— 同一套 Provider 抽象，同时驱动「本机 Ollama」「AutoDL 上 vLLM 部署的 Qwen3」「云端商业 API」，浏览器里选模型就能流式对话；架构预留 Agent 循环、工具调用与会话持久化，后续能长成 WorkBuddy / DeepSeek Harness 那样的形态。
>
> **本期交付**：一个 git 仓库，`backend/`（FastAPI）+ `frontend/`（React），`pnpm build` 后单进程起服务，打开浏览器即可对话。
>
> **验收口径**：自己在生成的图形页面上，分别选「本地模型」和「云端 API」，各发一句话，看到逐字流式回答即通过（含 AutoDL 上那个 Qwen3）。

---

## 0. 一页速览（决策清单）

| 决策点 | 选择 | 一句话理由 |
| --- | --- | --- |
| 后端 | FastAPI + Uvicorn（Python 3.11） | 异步流式天然、SSE 简单、和后续 ReAct 循环同语言 |
| 前端 | Vite + React 18 + TypeScript + Tailwind | 无 SSR 负担，构建产物可直接被 FastAPI 托管，单进程部署 |
| 模型接入 | **自研 `httpx` 双 Provider**（ollama-native / openai-compat） | 三后端只归一到两个协议；不引 SDK、不锁版本、`num_ctx` 能真正传进去 |
| 流式协议 | 后端统一 SSE（`text/event-stream`），前端 `fetch + ReadableStream` 手解析 | POST 请求无法用 `EventSource`；40 行解析器换零依赖 |
| 会话存储 | SQLite（`sqlite3` 标准库 + 薄 DAO） | 零运维，M2 即满足"刷新不丢" |
| 配置 | `models.yaml`（模型清单，入库）+ `.env`（密钥，不入库） | 加一个后端 = 加一段 YAML，不改代码 |
| AutoDL 连通 | **只能走 SSH 隧道**（实测 vLLM 监听 `127.0.0.1:8000`，6006 不通） | 隧道最稳且可复用本地端口，实测 TTFT 57–63ms |
| 与旧文档关系 | 以「方案 A」的 Provider 层为骨架，方案 C 的 LiteLLM 降级留到 M4 | 前期投入不浪费，避免一开始就多进程 |

---

## 1. 意图解读：长期目标 → 短期交付

### 1.1 长期（不实现，但这决定 v1 的接口形状）

你要的是 WorkBuddy 那种「一句话下任务、自动规划执行、交付可验收结果」的**任务型 agent**，加上 DeepSeek Harness 那种「会话 + 工具 + 可中断可恢复」的**运行时**。两者共同的内核只有四件事：

```
模型接入 → 事件流 → 会话状态 → 工具循环
```

上面四件事之上，WorkBuddy 加的是「任务/工作流 + 本地文件 + 多模态 + 连接器」，DSH 加的是「CLI/IDE 多入口 + 权限与沙箱 + 子 agent 编排」。**所有这些都长在第一层上**，所以 v1 的正确投资方向是：**把第一层的抽象做对，其余一律不做。**

### 1.2 短期（本期真正要写的）

| 能力 | v1（M0–M2，本次交付） | 后续 |
| --- | --- | --- |
| 浏览器图形对话（流式、Markdown、思考折叠） | ✅ | — |
| 本机 Ollama（原生协议，`num_ctx` 生效） | ✅ | 更多本地引擎（llama.cpp / lmstudio） |
| AutoDL vLLM 上的 Qwen3 | ✅ | 多实例、负载均衡 |
| 云端 API（DeepSeek / OpenAI 兼容） | ✅ | 更多厂商、计费统计 |
| 模型下拉 + 健康状态点 + 错误原文可视 | ✅ | 自动降级（接 LiteLLM） |
| 会话持久化 + 停止生成 + 重试 | ✅ | 会话搜索、分支 |
| 工具调用 / ReAct 循环 | 接口预留 | M3 |
| OpenAI 兼容 `/v1` 对外 + trace + 金标集回归 | — | M4 |

### 1.3 明确不做（避免范围失控）

不做桌面客户端、不做多用户登录鉴权、不做 MCP/技能市场、不做 RAG/向量库、不做 tokenizer 精确计数（用估算 + 余量）、不做 Docker 化部署（本地跑通为先）、不做流式工具调用的并行合并（M3 再做）。

---

## 2. 总体架构

```
┌──────────────────────────────────────────────────────────────┐
│  浏览器（React SPA）                                          │
│  会话列表 │ 消息流(流式) │ 思考折叠 │ 模型下拉 │ 停止 │ 错误横幅   │
└───────────────────────────┬──────────────────────────────────┘
                            │ POST /api/chat  (SSE, fetch+ReadableStream)
                            │ GET  /api/models · /api/sessions
┌───────────────────────────▼──────────────────────────────────┐
│  FastAPI（单进程，同时托管前端静态产物）                        │
│  api/health · api/models · api/sessions · api/chat            │
│  core/: config · events · errors · logging                    │
│  agent/: loop.py(本期单轮) · context.py(预算裁剪)              │
│  store/: sqlite 会话与消息                                     │
└───────────────────────────┬──────────────────────────────────┘
                            │ AsyncIterator[Event]
┌───────────────────────────▼──────────────────────────────────┐
│  Provider 层（唯一需要理解协议差异的地方）                      │
│  OllamaNative      OpenAICompat        Mock(离线测试)          │
│  /api/chat NDJSON  /v1/chat/completions SSE                   │
└──────┬──────────────────────────┬─────────────────────────────┘
       │ httpx.AsyncClient        │ httpx.AsyncClient
       ▼                          ▼
  Ollama 127.0.0.1:11434     ① AutoDL vLLM 127.0.0.1:18000/v1（SSH 隧道，qwen3-30b-a3b）
       (qwen3:4b)            ② AutoDL 自定义服务（当前不可用：只监听回环）
                             ③ 云端 API https://api.deepseek.com/v1
```

**关键设计**：`kind` 只有两个值 —— `ollama-native` 和 `openai-compat`。AutoDL 的 vLLM 与 DeepSeek API 共享同一个类，区别只是 `base_url` / `api_key` / `extra_body`。**"本地"与"云端"是配置属性，不是代码分支。**

---

## 3. 技术选型

| 层 | 选型 | 版本建议 | 理由 |
| --- | --- | --- | --- |
| 后端框架 | FastAPI | `fastapi>=0.115,<0.120` | `StreamingResponse` + async generator 直接对上事件流 |
| 服务器 | Uvicorn | `uvicorn[standard]>=0.32` | 标准 extras 带 `httptools`，SSE 延迟更低 |
| HTTP 客户端 | httpx | `httpx>=0.28,<1.0` | 原生 async `client.stream()`，断开即取消上游 |
| 配置校验 | pydantic v2 + pydantic-settings | `>=2.9` | `models.yaml` 结构与 `.env` 一起校验，启动即失败 |
| YAML | PyYAML | `>=6.0` | 读 `models.yaml` |
| 数据库 | `sqlite3`（标准库） | — | 免依赖；一层薄 DAO 足够，不上 ORM |
| 测试 | pytest + pytest-asyncio + `respx`(可选) | — | Mock Provider 回放 fixture，不打网络 |
| 前端构建 | Vite | `^6` | 秒级启动，产物可静态托管 |
| 前端框架 | React + TypeScript | React 18 / TS 5.6 | 生态与可维护性 |
| 样式 | Tailwind CSS | `^4` | 不引组件库，避免样式体系绑架 |
| Markdown | `react-markdown` + `remark-gfm` | 最新 | 回答里代码块/表格可读 |
| 状态 | React hooks（可选 Zustand） | — | v1 组件少，先用 `useReducer` 够用 |

**为什么不用 Next.js**：本期没有 SEO、没有服务端渲染需求，引入 Next 只会把"一个进程"变成"两个进程 + 两个构建"。
**为什么不用 LangChain / LangGraph**：v1 只需要两个协议适配，框架的抽象反而会挡住 `num_ctx`、`reasoning_content`、`extra_body` 这三处必须精确控制的地方（详见旧文档《方案B》§4 与 §9）。
**为什么自研 SSE 解析而不是 `openai` SDK**：ollama 原生协议本身就没有 SDK；两个解析器各 ≈30 行，配合 Mock 回放单测，可控性远高于被 SDK 版本牵着走。代价是要自己处理跨行分片（已在 §5.3 列出边界用例）。

---

## 4. 仓库结构（交付物形态）

```
prosperity-harness/
├─ README.md                     # 5 分钟跑起来：依赖、启动、AutoDL 接入
├─ .gitignore                    # .venv/ node_modules/ frontend/dist/ *.db .env
├─ .env.example                  # 密钥模板（真 .env 不入库）
├─ models.yaml                   # 模型清单（唯一需要改的配置文件）
├─ backend/
│  ├─ requirements.txt
│  └─ app/
│     ├─ main.py                 # FastAPI 装配 + 静态托管 + 生命周期探测
│     ├─ api/
│     │  ├─ health.py            # /api/health
│     │  ├─ models.py            # /api/models（含健康状态）
│     │  ├─ sessions.py          # /api/sessions CRUD
│     │  └─ chat.py              # /api/chat（SSE）
│     ├─ core/
│     │  ├─ config.py            # models.yaml + env 插值 + pydantic 校验
│     │  ├─ events.py            # TextDelta / ReasoningDelta / ToolCallDelta / Usage / End / Error
│     │  ├─ errors.py            # 统一错误码 → 前端可直接展示
│     │  └─ logging.py           # 结构化日志（run_id / provider / ttft / tokens）
│     ├─ providers/
│     │  ├─ base.py              # Provider 协议
│     │  ├─ ollama_native.py     # NDJSON
│     │  ├─ openai_compat.py     # SSE（vLLM / DeepSeek / OpenAI 共用）
│     │  ├─ think_split.py       # <think> 标签切分（实测必需，见 §5.3②）
│     │  └─ mock.py              # 离线回放
│     ├─ agent/
│     │  ├─ context.py           # token 预算与裁剪
│     │  └─ loop.py              # 本期单轮；M3 换 ReAct
│     ├─ store/
│     │  ├─ db.py                # 连接与迁移
│     │  └─ repo.py              # sessions / messages 读写
│     └─ tools/registry.py       # 本期空表，M3 填
├─ frontend/
│  ├─ package.json · vite.config.ts · tailwind.config.ts
│  └─ src/
│     ├─ main.tsx · App.tsx
│     ├─ api/client.ts           # fetch + SSE 手动解析 + AbortController
│     ├─ hooks/useChat.ts        # 流式状态机
│     └─ components/             # Sidebar / MessageList / ThinkingBlock / ModelPicker / Composer / ErrorBanner
├─ scripts/
│  ├─ autodl-tunnel.ps1          # 一键起 SSH 隧道
│  └─ smoke.ps1                  # 三后端 curl 冒烟
└─ docs/
   ├─ harness方案.md             # 本文
   └─ adr/                       # 关键决策记录（可选）
```

---

## 5. 统一模型接入层（本方案的核心）

### 5.1 两个 kind 覆盖全部后端

| 目标 | `kind` | `base_url` 示例 | 关键参数 |
| --- | --- | --- | --- |
| 本机 Ollama | `ollama-native` | `http://127.0.0.1:11434` | `num_ctx`、`keep_alive`、`think` |
| AutoDL vLLM（隧道/自定义服务） | `openai-compat` | `http://127.0.0.1:18000/v1` | `extra_body.chat_template_kwargs` |
| DeepSeek / OpenAI / 硅基流动 | `openai-compat` | `https://api.deepseek.com/v1` | `api_key` |

### 5.2 接口

```python
# providers/base.py
from typing import AsyncIterator, Protocol, Sequence
from ..core.events import Event
from ..core.types import ChatMessage, ChatOptions, HealthStatus

class Provider(Protocol):
    id: str
    kind: str
    context_window: int

    async def list_models(self) -> list[str]:
        """探活并返回后端实际可用的模型名（用于纠正配置）"""

    async def health(self) -> HealthStatus: ...

    def chat_stream(
        self,
        messages: Sequence[ChatMessage],
        opts: ChatOptions,
    ) -> AsyncIterator[Event]:
        """点号是刻意的：本函数返回 async generator，不做 IO，取消由调用方负责"""
```

`list_models()` 不是装饰。**AutoDL 上最常见的失败是"模型名不是你以为的那个"**：`--served-model-name` 一旦没生效，vLLM 会用模型路径当名字（见 §9.3）。启动时拉一次 `/v1/models`，配置里的 `model` 不在返回列表里就直接在 UI 上标红并列出候选，比让用户对着 404 猜半小时划算。

**顺带还能省掉手填窗口**：vLLM 的 `/v1/models` 会返回 `max_model_len`（实测本实例返回 `8192`），所以 `context_window` 的取值顺序是 **`/v1/models` 探测值 > `models.yaml` 配置值 > 默认 4096**，并在 `/api/models` 里把"探测值 vs 配置值不一致"标出来。配置写错窗口是 vLLM 400 的第一大来源，能自动纠正就别让人填。

### 5.3 三处必须精确处理的差异

**① 上下文窗口**（最要命的静默失败）

```python
# ollama_native.py —— 只有原生协议能带上 num_ctx
payload = {
    "model": self.model,
    "messages": [m.to_ollama() for m in messages],
    "stream": True,
    "think": opts.thinking,                    # Qwen3 思考开关（新版 Ollama 支持）
    "options": {
        "num_ctx": self.context_window,        # ← 走 /v1 兼容层时这个字段会被丢掉
        "temperature": opts.temperature,
        "num_predict": opts.max_tokens,
    },
    "keep_alive": self.keep_alive,             # "30m" / -1 常驻
}
```

vLLM 侧相反：窗口是**部署期** `--max-model-len` 决定的，请求改不了；`max_tokens` 超过剩余长度会直接 400。所以客户端必须做预算（§10），不能盲发。

**② 思考内容**（本项目**已实测**：这台 vLLM 没开 reasoning parser，`<think>` 混在正文里）

| 后端 | 实测/预期行为 | 处理 |
| --- | --- | --- |
| 本机 Ollama（Qwen3） | 原生 `message.thinking` 字段；关思考用 `think: false` | 直接映射 `ReasoningDelta` |
| AutoDL vLLM（Qwen3，**当前未加 `--reasoning-parser`**） | `delta.content` 以 `<think>\n……` 开头，**整段思考混在正文里**，`reasoning_content` 恒为 `null` | 见下方「兼容模式」 |
| AutoDL vLLM（若加 `--reasoning-parser qwen3`） | `delta.reasoning_content` 独立返回 | 直接映射 |
| DeepSeek API | `delta.reasoning_content`（仅 `deepseek-reasoner`） | 直接映射 |

**兼容模式（本期必须实现）**：Provider 里加一层 `ThinkSplitter`，把正文中 `<think>` / `</think>` 之间的内容切出来转成 `ReasoningDelta`，对三种情况都成立——有 `reasoning_content` 就直接用；没有就切标签；两者都没有就退化为纯正文。好处是：**不用去动那台机器上跑着 9 天的 vLLM 进程**（同实例还有 RAG 服务在用），代码这边就把问题解决掉。

```python
# providers/think_split.py —— 流式状态机，需缓存未闭合的残片
class ThinkSplitter:
    def __init__(self): self.open_tag = False; self.buf = ""
    def feed(self, text: str) -> list[Event]:
        self.buf += text; out = []
        while self.buf:
            tag = "</think>" if self.open_tag else "<think>"
            i = self.buf.find(tag)
            if i < 0:                        # 无标签：留 8 字节防跨界切断
                if len(self.buf) > 8:
                    chunk, self.buf = self.buf[:-8], self.buf[-8:]
                    out.append(ReasoningDelta(chunk) if self.open_tag else TextDelta(chunk))
                break
            seg, self.buf = self.buf[:i], self.buf[i + len(tag):]
            if seg: out.append(ReasoningDelta(seg) if self.open_tag else TextDelta(seg))
            self.open_tag = not self.open_tag
        return out
```

**顺带两条实测出来的硬规则**：
- **`stream_options` 只能在 `stream=true` 时发**，否则 vLLM 直接 400：`Stream options can only be defined when stream=True`。所以非流式分支要剔除它，别做无脑 `merge`。
- **思考开着时 `max_tokens` 必须给足**：实测 `max_tokens=128` 全被思考吃光，`finish_reason=length`，正文一个字都没出来。要么关思考，要么 `max_tokens ≥ 1024`。

**③ 工具调用分片**：两边的 `tool_calls` 都是按 `index` 增量分片的，`arguments` 是字符串片段。必须按 index 累积后整体 `json.loads`，逐片解析必然失败。v1 里这条走单测覆盖（Mock 回放），M3 才接真实工具。

### 5.4 逻辑别名

前端只认 `model_id`（`local/qwen3-4b`、`cloud/qwen3-30b-a3b`、`api/deepseek-chat`），后端映射到 `models.yaml` 里的一条配置。物理后端换机器、换端口、换服务名，前端一行不改。

---

## 6. 后端 API 契约

### 6.1 端点

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/api/health` | 自身 + 各 provider 探活结果、版本 |
| GET | `/api/models` | 聚合模型清单：`{id, label, kind, group, status, context_window, detail}` |
| GET | `/api/sessions` | 会话列表（按更新时间倒序） |
| POST | `/api/sessions` | 新建会话，返回 `session_id` |
| GET | `/api/sessions/{id}/messages` | 历史消息（刷新/切换后可回看） |
| DELETE | `/api/sessions/{id}` | 删除 |
| POST | `/api/chat` | **SSE 主端点**：`{session_id, model_id, input}` 或追加历史 |
| POST | `/api/chat/{run_id}/cancel` | 显式取消（前端也会在断开时隐式取消） |
| GET | `/v1/models` · POST `/v1/chat/completions` | M4：把自己暴露成 OpenAI 兼容服务 |

### 6.2 SSE 事件协议

统一 `event: <type>` + `data: <json>`，一条事件一行数据，`\n\n` 结尾：

```
event: start
data: {"run_id":"r_01H...","model_id":"cloud/qwen3-30b-a3b","ts":1765000000}

event: reasoning
data: {"text":"用户问的是……"}

event: text
data: {"text":"你好"}

event: usage
data: {"prompt_tokens":18,"completion_tokens":5,"ttft_ms":420}

event: end
data: {"reason":"stop","elapsed_ms":3120}
```

| type | 载荷 | 前端行为 |
| --- | --- | --- |
| `start` | run_id, model_id | 建立气泡、置为流式中 |
| `text` | text | 追加正文 |
| `reasoning` | text | 追加到折叠区（默认收起） |
| `tool_call` / `tool_result` | id, name, args / content | M3 渲染卡片 |
| `usage` | tokens, ttft_ms | 气泡脚注显示 |
| `end` | reason: `stop` / `length` / `aborted` / `error` | 收尾、解锁输入框 |
| `error` | code, message, detail | 错误横幅（**保留上游原文**，便于排障） |

心跳：每 15s 发一行 `: ping\n\n`，防止中间代理超时静默断流。

响应头固定带：`Cache-Control: no-cache`、`X-Accel-Buffering: no`、`Connection: keep-alive`。

### 6.3 错误模型

```json
{"type":"error","code":"upstream_model_not_found","message":"模型 cloud/qwen3-30b-a3b 在后端不存在",
 "detail":"GET /v1/models 返回 [\"qwen3\"]","hint":"把 models.yaml 的 model 改成 qwen3，或检查 --served-model-name"}
```

前端只负责展示 `message` + `hint`，`detail` 折叠进「详情」。这条决定了你自己的排障体验——**错误必须显示上游原文**，不能吞成"请求失败"。

---

## 7. 前端设计

### 7.1 页面（单页三栏）

```
┌───────────┬──────────────────────────────────────┬────────────┐
│ 会话列表    │  顶部：模型下拉(●local ●cloud ●api) 新会话 │ (M2) 详情   │
│ + 新建      ├──────────────────────────────────────┤ 参数      │
│            │  消息流（Markdown / 代码块 / 思考折叠）   │ usage     │
│ 〇 你好      │  ...                                  │ TTFT      │
│ 〇 写个函数   │  ▍ 流式光标                            │ 原生错误   │
│            ├──────────────────────────────────────┤            │
│            │  输入框（Enter 发送 / Shift+Enter 换行） │            │
└───────────┴──────────────────────────────────────┴────────────┘
```

模型下拉按 `group` 分组：**本地**（Ollama）、**云端 GPU**（AutoDL）、**云端 API**；每项带状态点（绿=探活通过 / 灰=未知 / 红=不可达，hover 显示原因）。**这是本方案与"随便写个聊天页"最大的差别**：模型连通性在 UI 上是一等信息。

### 7.2 组件与状态

| 组件 | 职责 |
| --- | --- |
| `Sidebar` | 会话 CRUD、当前会话高亮 |
| `ModelPicker` | 分组下拉 + 状态点 + 上下文窗口提示 |
| `MessageList` | 消息渲染、自动滚底（用户上滚时暂停自动滚） |
| `MessageBubble` | 正文 + `ThinkingBlock` + usage 脚注 + 复制 |
| `ThinkingBlock` | 折叠态一行摘要，展开看全文（Qwen3 思考过程） |
| `Composer` | 输入、发送、`AbortController` 停止按钮 |
| `ErrorBanner` | 错误 + hint + 「重试」 |
| `useChat` | 流式状态机：`idle | connecting | streaming | done | aborted | error` |

### 7.3 流式消费（40 行，零依赖）

```ts
// api/client.ts
export async function* streamChat(req: ChatReq, signal: AbortSignal) {
  const res = await fetch('/api/chat', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(req),
    signal,
  });
  if (!res.ok || !res.body) throw new Error(await res.text());

  const reader = res.body.getReader();
  const dec = new TextDecoder();
  let buf = '';
  for (;;) {
    const { done, value } = await reader.read();
    if (done) break;
    buf += dec.decode(value, { stream: true });
    let i;
    while ((i = buf.indexOf('\n\n')) >= 0) {
      const raw = buf.slice(0, i);
      buf = buf.slice(i + 2);
      const ev = parseSSE(raw); // 多行 data 用 "\n" 拼接，忽略 ":" 注释行
      if (ev) yield ev;
    }
  }
}
```

要点：
- **用 `fetch` 不用 `EventSource`**（后者只支持 GET，带不了请求体）；
- 停止 = `controller.abort()`，同时后端在 generator 里 `await` 的 `client.stream()` 上下文退出 → **上游请求真断**（Ollama 停止生成、vLLM 释放 KV cache）；
- 解析器边界用例：`\n\n` 被切在 chunk 之间、`data:` 后无空格、心跳注释行、`[DONE]` 哨兵。

### 7.4 交互验收点（对应第 11 节）

模型下拉三组齐全且状态点正确 / 本机模型逐字输出 / 切 AutoDL 后同样流式且能看思考 / 切 API 正常 / 中途停止立即停 / 顶栏能看出哪家不可达。

---

## 8. 配置与密钥

> **已实测确认的环境（2026-12-12，SSH 直连实例核对）**
>
> | 项 | 实测值 |
> | --- | --- |
> | 实例 | `autodl-container-f8syd2d2dq-eeb28091`，西北 B 区，128 核 / 503G 内存 |
> | GPU | RTX 4080 SUPER **32G**（`memory.total=32760 MiB`），已用 24.1G，剩 ~8G |
> | vLLM | **0.34.0**，`vllm serve`，已连续运行 **9 天 22 小时** |
> | 模型 | `Qwen3-30B-A3B-GPTQ-Int4`（MoE，激活 3B，INT4 量化，`gptq_marlin`） |
> | `--served-model-name` | **`qwen3-30b-a3b`**（`GET /v1/models` 的 `id` 就是它） |
> | `--max-model-len` | **8192**（`/v1/models` 里也直接返回 `max_model_len: 8192`，可自动读取） |
> | 监听 | **`--host 127.0.0.1 --port 8000`** → **只能走 SSH 隧道，自定义服务 6006 打不通** |
> | 鉴权 | 未设 `--api-key` → `api_key` 填 `EMPTY` 占位即可 |
> | 其他 | `--gpu-memory-utilization 0.74 --max-num-seqs 2 --enable-auto-tool-choice --tool-call-parser hermes` |
> | 注意 | 该实例上还跑着一套 RAG 项目（bge-small-zh 向量 + bge-reranker），**不要停或重启那个 vLLM 进程** |
>
> 下面配置已按实测值写好，可直接用。

```yaml
# models.yaml
default: local/qwen3-4b            # 本机是 4060 Laptop 8G，默认给本地小模型；想默认用大模型改成 cloud/qwen3-30b-a3b

providers:
  - id: local
    kind: ollama-native
    base_url: http://127.0.0.1:11434
    keep_alive: 30m
    models:
      - id: local/qwen3-4b
        model: qwen3:4b                 # 必须存在于 `ollama list`
        label: Qwen3-4B（本机 Ollama）
        context_window: 8192            # 映射到 options.num_ctx
        temperature: 0.7
        max_tokens: 2048
      - id: local/qwen3-1.7b
        model: qwen3:1.7b               # 8G 显存最稳的兜底
        label: Qwen3-1.7B（本机）
        context_window: 8192

  - id: cloud                      # AutoDL vLLM，经 SSH 隧道暴露到本地 8000
    kind: openai-compat
    base_url: ${AUTODL_BASE_URL}    # http://127.0.0.1:18000/v1
    api_key: ${AUTODL_API_KEY}      # 未设 --api-key，填 EMPTY
    models:
      - id: cloud/qwen3-30b-a3b
        model: ${AUTODL_MODEL_NAME:-qwen3-30b-a3b}
        label: Qwen3-30B-A3B（AutoDL vLLM）
        context_window: 8192         # 必须 == --max-model-len，否则 400
        max_tokens: 1024
        thinking: false              # 见 §5.3②：默认关思考，避免 max_tokens 被思考吃光
        extra_body: { chat_template_kwargs: { enable_thinking: false } }

  - id: api
    kind: openai-compat
    base_url: ${DEEPSEEK_BASE_URL:-https://api.deepseek.com/v1}
    api_key: ${DEEPSEEK_API_KEY}
    models:
      - id: api/deepseek-chat
        model: deepseek-chat
        label: DeepSeek-Chat（云端 API）
        context_window: 65536
```

```bash
# .env.example（真 .env 进 .gitignore）
AUTODL_BASE_URL=http://127.0.0.1:18000/v1
AUTODL_API_KEY=EMPTY
AUTODL_MODEL_NAME=qwen3-30b-a3b
DEEPSEEK_BASE_URL=https://api.deepseek.com/v1
DEEPSEEK_API_KEY=sk-xxxx
```

规则：**密钥只存在于后端进程环境变量**，永不进前端、永不进 `models.yaml`、永不进日志（日志对 `api_key` 做 `sk-***` 脱敏）。`.env.example` 入库，`.env` 不入库。

插值语法支持 `${VAR}` 与 `${VAR:-默认值}`；变量缺失又没有默认值时，启动直接失败并指明是哪个模型的哪个字段（不要留到第一次对话才 401）。

### 8.1 本地启动

```powershell
# 后端（新终端）
cd backend
python -m venv .venv; .\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
$env:PYTHONIOENCODING="utf-8"
uvicorn app.main:app --reload --port 8000

# 前端（新终端）
cd frontend
pnpm install
pnpm dev            # http://127.0.0.1:5173 ，/api 由 vite 代理到 8000
```

交付形态（单进程，验收时用这个）：

```powershell
cd frontend; pnpm build            # 产物 frontend/dist
cd ..\backend; uvicorn app.main:app --port 8000
# 浏览器打开 http://127.0.0.1:8000 ，FastAPI 直接托管 dist，无需第二个进程
```

---

## 9. AutoDL + vLLM 接入手册

### 9.1 启动（AutoDL 实例内）

```bash
# ── 这台机器上【正在运行】的真实命令（已 SSH 核对，可直接照抄）──
/root/autodl-tmp/rag/rag-venv/bin/vllm serve \
  /root/autodl-tmp/rag/models/Qwen3-30B-A3B-GPTQ-Int4 \
  --served-model-name qwen3-30b-a3b \
  --host 127.0.0.1 --port 8000 \
  --quantization gptq_marlin --dtype float16 \
  --max-model-len 8192 \
  --gpu-memory-utilization 0.74 \
  --max-num-seqs 2 \
  --enable-auto-tool-choice --tool-call-parser hermes
```

要点（都来自实测，不是推荐值）：
- 用的是 `vllm serve` 子命令（不是 `python -m vllm.entrypoints...`），vLLM **0.34.0**。
- `--host 127.0.0.1` → **只能 SSH 隧道**；想用自定义服务必须改成 `--host 0.0.0.0 --port 6006`（但那样对外暴露，且同实例还有 RAG 在用）。
- `--max-model-len 8192` 很紧（30B-A3B 是 MoE，KV cache 相对省，但 8192 就是上限，超了 400）。
- `--max-num-seqs 2` → **同时只能 2 路**，第 3 路进队列（实测约多等 0.5s）。harness 侧信号量设 2 即可，别开更多。
- **没加 `--reasoning-parser qwen3`**，所以思考内容混在正文里 → 由后端 `ThinkSplitter` 兼容（§5.3②），**不要为此重启进程**。
- 没设 `--api-key` → `AUTODL_API_KEY=EMPTY`。

显存参考（Qwen3-30B-A3B INT4，权重约 18G + KV）：32G 卡上 `--gpu-memory-utilization 0.74` 恰好留下 ~8G 余量。如果是 8B bf16 方案，24G 卡配 `--max-model-len 8192~16384`。

### 9.2 三种连通方式

| 方式 | 做法 | 优点 | 缺点 | 本机适用性 |
| --- | --- | --- | --- | --- |
| **A. SSH 隧道** | `ssh -CNg -L 18000:127.0.0.1:8000 root@connect.weste.seetacloud.com -p 14392` | 最稳、无代理缓冲、TTFT 实测 60ms | 需保持进程常驻；断线要重连 | ✅ **当前唯一可用**（vLLM 只听 127.0.0.1:8000） |
| **B. AutoDL 自定义服务** | 必须 `--host 0.0.0.0 --port 6006`，再用控制台给的 `https://xxx.seetacloud.com:8443` | 无需本地隧道 | 代理可能缓冲 SSE；需重启 vLLM（会打断同实例的 RAG） | ❌ 当前不通（实测 6006 无响应） |
| **C. 公网 IP / frp** | 自建内网穿透 | 可长期 | 成本高、有安全风险 | 本期不做 |

隧道脚本（**已用你的实例验证过端口与地址**）：

```powershell
# scripts/autodl-tunnel.ps1
$ADHOST = $env:AUTODL_SSH_HOST   # connect.weste.seetacloud.com
$ADPORT = $env:AUTODL_SSH_PORT   # 14392
ssh -CNg -L 18000:127.0.0.1:8000 "root@$ADHOST" -p $ADPORT
# 验证：另开终端 curl http://127.0.0.1:18000/v1/models 应返回 qwen3-30b-a3b
```

> 隧道起来后 `models.yaml` 的 `base_url` 就是 `http://127.0.0.1:18000/v1`，**和"本地模型"在地址上完全一样**。这正是 Provider 层只按"协议"分 kind、而不按"本地/云端"分叉的原因。
>
> **为什么是 18000 而不是 8000**：harness 自己（uvicorn）要占 8000，隧道再抢 8000 会端口冲突。所以隧道统一映射到 18000，`.env` 的 `AUTODL_BASE_URL` 也跟着指 18000。这条是写代码时才发现的硬约束。
>
> 密码登录的 `ssh` 会交互式要密码，脚本化时要么先 `ssh-keygen` 并把公钥塞进实例的 `~/.ssh/authorized_keys`（推荐，见附录 A），要么直接手工敲一次。

### 9.3 实测踩坑清单（按出现概率排序，★ = 本实例已实证）

| # | 现象 | 真因 | 处置 |
| --- | --- | --- | --- |
| 1 | 端口不是 6006、模型名变成一堆路径 | 命令里的 `--` 被编辑器/复制粘贴换成了中文 `–`，vLLM 全用默认值（8000、模型路径当名） | 命令行里确认是 ASCII 双连字符；启动后用 `GET /v1/models` 核对 |
| 2★ | **正文里出现 `<think>` 一整段思考** | 启动没加 `--reasoning-parser qwen3`，`reasoning_content` 恒为 `null` | 后端 `ThinkSplitter` 切标签（§5.3②），不动运行中的进程 |
| 3★ | **`stream=false` 时带 `stream_options` 直接 400** | vLLM 严格校验：`Stream options can only be defined when stream=True` | 非流式分支剔除该字段 |
| 4★ | **回答空了、`finish_reason=length`** | `max_tokens=128` 全被思考消耗，正文还没开始就截断 | 关思考（`enable_thinking:false`）或 `max_tokens ≥ 1024` |
| 5★ | **自定义服务 6006 打不通** | vLLM 监听在 `127.0.0.1:8000`，容器外不可达 | 只能 SSH 隧道；或改 `--host 0.0.0.0 --port 6006`（会打断 RAG） |
| 6 | `/v1/models` 里名字与 `--served-model-name` 不符 | 参数没生效 | 以 `/v1/models` 为准，harness 启动即校验并列出候选 |
| 7 | 请求 400 `max_tokens` 超长 | `max_tokens` + prompt > `--max-model-len`(8192) | 客户端做预算，`context_window` 取探测到的 `max_model_len` |
| 8 | 隧道连上但 502 | 容器内只监听回环、或隧道本地端口映射错 | `-L 18000:127.0.0.1:8000` 与远端端口必须一致 |
| 9 | 第 3 个并发请求明显变慢 | `--max-num-seqs 2` | harness 侧信号量设 2，或在 UI 提示"排队中" |

### 9.4 实测性能基线（Windows → SSH 隧道 → vLLM，Qwen3-30B-A3B-Int4）

| 场景 | 实测 |
| --- | --- |
| 首字节（TTFT），关思考、短 prompt | **57–63 ms**，与本地 Ollama 小模型同一量级 |
| 完整流式回答（~200 token） | 0.93–1.0 s，SSE 分成 20–43 个数据块到达，**逐块可见，无代理缓冲** |
| 非流式同一请求 | 1.1–1.3 s |
| 3 路并发（上限 2） | 全部成功，第 3 路首字节 0.577s vs 前两路 0.06s（排队约 0.5s） |
| 思考开启、`max_tokens=128` | 正文为空 + `finish_reason=length`（见踩坑 #4） |

结论：**流式体验完全够用**，这条链路的瓶颈不在网络（隧道开销 <10ms 量级），而在模型思考长度与 `max-num-seqs`。

---

## 10. 会话与上下文预算

1. **预算公式**：`可用 prompt = context_window - max_tokens - 工具/系统开销(≈400 tokens)`，再留 10% 余量。
2. **截断策略**：system 永不截断且置首；从最老的**完整轮次**开始成对丢弃（user+assistant 一起，tool 消息与其调用成组），绝不留下半个 tool 对（否则后端 400）。
3. **粗估 token**：中文按 1 字 ≈ 1 token、英文按 4 字符 ≈ 1 token，向上取整。v1 不引 tokenizer，靠余量兜住。
4. **触发提醒**：估算超过 80% 时在 UI 给一条"上下文接近上限，历史将开始丢弃"的提示——比静默失忆好得多。
5. **持久化**：每条消息落 SQLite（`sessions` / `messages` / `runs` 三表），刷新可回看；`runs` 记录 model_id、ttft、tokens、结束原因，为 M4 的观测打底。

---

## 11. 里程碑与验收

| 阶段 | 内容 | 验收（可点验） | 估时 |
| --- | --- | --- | --- |
| **M0** 打通链路 | 仓库骨架、`models.yaml`、Ollama 原生 Provider、`/api/chat` SSE、最小聊天页 | 本机 Ollama（`qwen3:4b`）上逐字流式输出中文，多轮能记住上文 | 1 天 |
| **M1** 三后端 | openai-compat Provider、`ThinkSplitter`、模型下拉、`/api/models` 探活（含自动读 `max_model_len`）、隧道脚本 | 同一页面依次选中「本机 / AutoDL(`qwen3-30b-a3b`) / API」三家都能流式回答；关掉隧道后状态点变红并说明原因 | 1 天 |
| **M2** 可用性 | SQLite 会话、停止生成、重试、错误横幅、思考折叠、usage 脚注 | 刷新页面历史还在；点停止后上游立即停（`ollama ps` / nvidia-smi 可见）；错误能看懂 | 0.5 天 |
| **M3** Agent 化 | `read_file` 等 3 个工具、ReAct 循环（≤8 轮）、工具卡片、超时中断 | 模型能读一个文件并基于内容作答；工具报错不中断整个 run | 1 天 |
| **M4** 对外 + 观测 | `/v1/chat/completions` 兼容端点、trace（ttft/tokens/错误率）、20 条金标集回归脚本 | 第三方 OpenAI 客户端能直接连；一条命令输出通过率 | 0.5 天 |

**本期交付 = M0 + M1 + M2（约 2.5 天，≈1800 行代码）**，此时已满足你写的验收条件。M3/M4 是"验证架构没走歪"的探针，建议紧接着做，但不属于本次验收。

---

## 12. 测试与排障

```powershell
# scripts/smoke.ps1 —— 三层连通性，逐条看输出，不做重试魔法
Write-Host "1) Ollama 活着吗 / 有哪些模型"
curl.exe -s --max-time 5 http://127.0.0.1:11434/api/tags

Write-Host "2) 本地原生协议能流式吗（应看到多行 JSON 陆续输出）"
curl.exe -N --max-time 60 http://127.0.0.1:11434/api/chat `
  -d '{"model":"qwen3:4b","stream":true,"messages":[{"role":"user","content":"用一句话介绍你自己"}]}'

Write-Host "3) AutoDL vLLM：名字/窗口对不对（先看这个，再看对话）"
curl.exe -s --max-time 5 http://127.0.0.1:18000/v1/models

Write-Host "4) AutoDL 流式（-N 关闭缓冲；关思考 + 给足 max_tokens，否则正文可能为空）"
curl.exe -N --max-time 60 http://127.0.0.1:18000/v1/chat/completions `
  -H "Authorization: Bearer EMPTY" -H "Content-Type: application/json" `
  -d '{"model":"qwen3-30b-a3b","stream":true,"max_tokens":256,"chat_template_kwargs":{"enable_thinking":false},"messages":[{"role":"user","content":"hi"}]}'
```

判读：第 2 条逐行输出 = 原生链路通；第 3 条应看到 `"id":"qwen3-30b-a3b"` 和 `"max_model_len":8192`；第 4 条若"停顿几秒后整段蹦出"，就是代理缓冲，改走 SSH 隧道。

| 层 | 手段 | 覆盖点 |
| --- | --- | --- |
| Provider 单测 | `MockProvider` 回放 NDJSON/SSE fixture | 跨 chunk 分片、`[DONE]`、空行、`tool_calls` 按 index 合并 |
| API 集成 | `TestClient` + Mock Provider | SSE 事件顺序、取消路径、错误码 |
| 前端 | 手动 + （可选）Vitest 测 SSE 解析器 | 解析器边界（这是唯一值得单测的前端代码） |
| 端到端 | `scripts/smoke.ps1` + 浏览器点验 | 三后端连通性、TTFT |

排障口诀：**先看 `/api/health`，再看 `/api/models`，最后看错误横幅的 `detail`**。三层都绿还不对，问题一定在请求体（长度/参数），把 `detail` 里上游的 400 原文贴出来基本就能定位。

---

## 13. 风险与规避

| 风险 | 后果 | 规避 |
| --- | --- | --- |
| 只走 Ollama `/v1` 兼容层 | `num_ctx` 丢失，长对话静默失忆 | 本地强制走原生 `/api/chat`（Provider 分 kind 的根因） |
| 上下文超限 | vLLM 400 / API 同样 | §10 预算 + 80% 提示 |
| SSE 被代理缓冲 | 回答"一次性蹦出"，体验崩坏 | 开发期走 SSH 隧道；响应头禁缓冲；15s 心跳 |
| 模型名/端口与预期不符 | 404 或连不上，排障耗时 | 启动即探 `/v1/models` 并核对，UI 列候选（§5.2、§9.3） |
| 断开不取消上游 | Ollama 空转烧 CPU；vLLM 占 KV cache | `AbortController` + generator 内 `async with client.stream()` |
| 密钥泄漏 | 直接经济损失 | 只在后端 env；`.gitignore`；日志脱敏；首 commit 前 `git diff --cached` 自查 |
| AutoDL 实例关机/换机 | 地址与端口全变 | 地址全部走 `.env`；换机只改 env，不改代码 |
| 范围膨胀（想做工具/多用户） | 交不出可验收的 v1 | 严格按 §1.3 的非目标执行；工具只留接口 |
| Windows 中文/编码 | 流式断字、乱码 | 后端 `PYTHONIOENCODING=utf-8`；前端 `TextDecoder` 按 UTF-8 流式解码 |

---

## 14. 与前三份方案的关系（决策）

采用**方案 A 的 Provider 层 + 方案 C 的服务化形态**，放弃方案 B 的框架封装：

- **A 的资产直接复用**：两个 Provider 类、事件模型、配置格式、上下文预算，全部照搬（甚至措辞都能对上）。
- **C 的思想后置**：`models.yaml` 的 `id/kind/base_url` 结构与 LiteLLM 的 `model_list` 同构。M4 想加自动降级/计量时，把 `base_url` 指向 LiteLLM 即可，**代码一行不改**——这正是旧文档 §11 说的演进路径。
- **不选 B 的理由**：v1 需要的三处精确控制（`num_ctx`、`reasoning_content`、`extra_body`）恰好都是框架要屏蔽的东西；且 B 的依赖树与版本耦合是本期唯一无收益的复杂度。

一句话：**先用 1200 行掌控全部协议细节，再用配置换回网关能力。**

---

## 15. 执行顺序（我建议的第一步）

1. 新建目录 `prosperity-harness/` 并 `git init` → 提交骨架（README + `.gitignore` + `.env.example` + `models.yaml`）；
2. 后端 M0：`config` → `events` → `ollama_native` → `/api/chat` SSE，用 `curl` 先跑通；
3. 前端 M0：单页 + `useChat` + 流式渲染，`vite build` 后由 FastAPI 托管；
4. AutoDL：SSH 隧道 + `/v1/models` 核对 + `openai_compat` 接上；
5. M2 补会话、停止、错误可视化 → 交给你验收。

**开工前需要确认的事 —— 已全部核实（2026-12-12 SSH 实测）**：

| 原问题 | 答案 |
| --- | --- |
| ① AutoDL 的模型名 | **`qwen3-30b-a3b`**（`Qwen3-30B-A3B-GPTQ-Int4`，MoE，激活 3B） |
| ② 显存与 `--max-model-len` | RTX 4080 SUPER **32G**，`--max-model-len 8192`，`--gpu-memory-utilization 0.74`，`--max-num-seqs 2` |
| ③ 是否再接第三家 | 暂不接；`models.yaml` 已按"加一段 YAML 就多一家"的方式留好，不写死 |

**本机侧还差一步（我没动，等你点头）**：本机是 **RTX 4060 Laptop 8G**，Ollama 已安装但**服务未运行、也没有任何已拉取的模型**。8G 显存建议 `ollama pull qwen3:4b`（约 2.5G，`qwen3:8b` 在 8G 卡上要压 `num_ctx` 才能跑）。要我现在执行吗？

**附录 A：免密码 SSH（强烈建议，隧道要常驻）**

```powershell
ssh-keygen -t ed25519 -f $env:USERPROFILE\.ssh\autodl_ed25519 -N '""'
type $env:USERPROFILE\.ssh\autodl_ed25519.pub | ssh -p 14392 root@connect.weste.seetacloud.com "mkdir -p ~/.ssh && cat >> ~/.ssh/authorized_keys"
# 之后即可无密码起隧道（放进 ~/.ssh/config 更省事）：
ssh -CNg -i $env:USERPROFILE\.ssh\autodl_ed25519 -L 18000:127.0.0.1:8000 root@connect.weste.seetacloud.com -p 14392
```

> AutoDL 的 `/root` 会随实例迁移保留，但**重装镜像会清掉**，换机后记得重做这一步；密码也建议换成密钥（这次的密码已在对话里出现过，验收完成后去控制台改一次）。

如果你要的只是"能跑起来看效果"，我可以直接按 M0 开始写代码；如果你希望这份方案先过一遍评审，我建议把 §0 和 §11 单独抽成一页 ADR。

---

## 16. 实现状态（2026-12-12 已落地）

方案里的 M0 + M2 已在本仓库实现并跑通，代码位置：

| 模块 | 文件 | 状态 |
| --- | --- | --- |
| 配置装载（`${VAR:-默认}` 插值） | `backend/app/core/config.py` | ✅ |
| 事件模型 + SSE 编码 | `backend/app/core/events.py` | ✅ |
| 错误翻译（带 hint） | `backend/app/core/errors.py` | ✅ |
| Ollama 原生 Provider（NDJSON / `num_ctx`） | `backend/app/providers/ollama_native.py` | ✅ 代码完成，本机未拉模型 |
| OpenAI 兼容 Provider（SSE / usage / tool 分片） | `backend/app/providers/openai_compat.py` | ✅ 已对 AutoDL 30B 实测 |
| `<think>` 切分兼容 | `backend/app/providers/think_split.py` | ✅ 6 条单测覆盖跨 chunk |
| 上下文预算（整轮裁剪） | `backend/app/agent/context.py` | ✅ 4 条单测 |
| SSE 端点 + 心跳 + 取消 + 落库 | `backend/app/api/chat.py` | ✅ |
| 会话/运行记录（SQLite） | `backend/app/store/db.py` | ✅ |
| 模型探活（自动读 `max_model_len`） | `backend/app/api/models.py` | ✅ |
| 前端单页（流式/Markdown/思考折叠/停止/会话） | `frontend/src/**` | ✅ |
| 工具注册表（now/calc/list_dir/read_file） | `backend/app/agent/tools.py` | ✅ M3 |
| ReAct 多步循环（usage 累加、End 单发、tool_limit） | `backend/app/agent/loop.py` | ✅ M3 |
| 工具卡片（参数/结果可折叠） | `frontend/src/components/MessageList.tsx` | ✅ M3 |
| 端到端 SSE 回归（假 OpenAI 后端跑完整工具往返） | `backend/tests/test_chat_sse.py` | ✅ M3 |
| 工作区文件接口（树 / 文本 / 原图 / 搜名） | `backend/app/api/fs.py`、`core/workspace.py` | ✅ M3.9 |
| 前端文件树 + 预览面板 + 引用进对话 | `frontend/src/components/FileTree.tsx`、`Preview.tsx` | ✅ M3.9 |
| @ 引用注入（system 注入，不落库） | `backend/app/agent/mentions.py` | ✅ M3.9 |
| 写工具 write_file / edit_file（权限两道关） | `backend/app/agent/tools.py` | ✅ M4.0 |
| 改动快照 + unified diff + `changes` 表 | `backend/app/agent/changes.py`、`api/changes.py` | ✅ M4.0 |
| 改动面板：卡片「+N −M」→ 右侧 diff → 打开文件 | `frontend/src/components/Changes.tsx` | ✅ M4.0 |
| 撤销：冲突检测 + 回滚记录（可再撤） | `api/changes.py`（`POST /changes/{id}/revert`） | ✅ M4.1 |
| 审批：写盘前确认、5 分钟超时即拒绝 | `agent/approvals.py`、`api/approvals.py` | ✅ M4.1 |
| 审批条：diff 预览 + 允许/拒绝 | `frontend/src/components/ApprovalBar.tsx` | ✅ M4.1 |
| 设置页（通用/模型/插件）+ 深色与浅色双主题 | `frontend/src/components/Settings.tsx`、`settings.ts`、`styles.css` | ✅ M3.5 |
| 工具清单只读端点 | `backend/app/api/tools.py` | ✅ M3.5 |
| 隧道 / 冒烟脚本 | `scripts/tunnel.ps1`、`scripts/smoke.ps1` | ✅ |

**实测结果**（本机 → 隧道 → AutoDL 30B，真实浏览器点击）：

- `/api/models`：`cloud/qwen3-30b-a3b` 状态 up，`context_window=8192` 且标记 `source=probe`；
- `/api/chat` SSE：`start → text×N → usage → end`，逐块到达；
- 浏览器实测一次问答：首字 215 ms、入 29 / 出 50 token、总 0.47 s，正文与 Markdown 正常渲染；
- 错误路径：选不可用的本地模型 → 收到 `upstream_unreachable` + 中文 hint，页面显示错误横幅而不是白屏；
- `pytest`：28 passed（新增 M3 的 11 条：工具边界 10 + 循环 6 + 端到端 SSE 1，覆盖跨片参数拼接与二次请求回填）。

**与本节前面描述的差异**（写代码时才确定的）：

1. 隧道本地端口从 8000 改为 **18000**（8000 归 harness 自己）；
2. `models.yaml` 的 `api_key: ${DEEPSEEK_API_KEY:-}` 留空即视为未配置，探活直接标红而不发请求；
3. 前端默认模型：若 `default` 不可用，自动落到第一个 up 的模型，避免一进来就报错；
4. **工具默认关闭**（`models.yaml` 里按模型写 `tools: true`）：R1 系没有工具模板，vLLM 未开
   `--enable-auto-tool-choice` 时会把调用写成正文；默认关掉比开了之后答非所问更容易排查。
   `max_steps` 默认 4，用尽时 `end.reason = tool_limit`；
5. 最后一步即使到达 `max_steps` 也会把工具执行完再结束，避免前端留下"只有调用、没有结果"的卡片。

---

## 17. 形态扩展：桌面版与手机版

同一份前端产物，三种外壳。**差异只有一个变量：连哪个服务器地址。**

| 形态 | 技术 | 后端在哪 | 地址 | 状态 |
| --- | --- | --- | --- | --- |
| 浏览器 | Vite 构建产物由 FastAPI 托管 | 同进程 | 同源 `:8000` | ✅ 已跑通 |
| **桌面版** | Electron 33 壳 | 壳自己拉起 `uvicorn` | `127.0.0.1:8765` | ✅ 已跑通 |
| **手机版** | Capacitor 7 + Android WebView | 局域网里那台 PC | `http://<内网IP>:8000` | ✅ 出包（debug APK） |

### 17.1 桌面壳只做三件事

```
Electron 主进程
 ├─ spawn(.venv/python -m uvicorn ... --port 8765)
 ├─ 轮询 /api/health 直到 200（最长 45s，失败则显示可读的排障页）
 └─ BrowserWindow.loadURL("http://127.0.0.1:8765/")   ← 就是浏览器那一份
```

好处：**不为桌面版维护第二套 UI**，也不会出现"网页能跑、客户端不行"的分裂。代价是后端仍是独立进程（这也是它敢直接操作本地文件、连 Ollama 的原因）。

收尾细节：Windows 上 `uvicorn` 会再起子进程，退出必须 `taskkill /pid <pid> /T /F` 杀整棵树，否则端口 8765 会一直被占。窗口尺寸写入 `%APPDATA%/Prosperity Harness/window-state.json`。

端口分配（三者不许打架）：

| 用途 | 端口 |
| --- | --- |
| 浏览器 / 局域网服务 | 8000 |
| 桌面壳内嵌后端 | 8765 |
| AutoDL 隧道 | 18000 |

### 17.2 手机端要解决的四个问题

手机连不上 PC 的 `127.0.0.1`，所以手机版**必然**是"连另一台机"的结构：

| 问题 | 解法 |
| --- | --- |
| 后端只监听回环 | `scripts/serve-lan.ps1` 绑 `0.0.0.0`，并打印真实内网地址（已排除 VMware/Radmin 虚拟网卡） |
| 跨域 | 后端 CORS 放行私网段 `10/8`、`192.168/16`、`172.16/12` + `capacitor://localhost` + 任意端口（正则） |
| 明文 HTTP 被 WebView 拒绝 | `AndroidManifest.xml` 加 `usesCleartextTraffic="true"`；`capacitor.config.ts` 里 `cleartext: true` + `allowMixedContent: true` |
| 地址不可同源 | 前端加「连接」设置：地址存 `localStorage`，带「测试连接」按钮直接打 `/api/health` |

顺带把小屏体验补上：侧边栏在 <760px 变抽屉（☰ 打开），顶栏隐藏次要信息。

### 17.3 构建链上的三个坑（都实际踩到了）

| 坑 | 现象 | 处置 |
| --- | --- | --- |
| Capacitor 9 要求 **Node ≥ 24** | 本机 Node 22 → `[fatal] The Capacitor CLI requires NodeJS >=24.0.0` | 降到 **Capacitor 7**（要求 Node ≥ 20，JDK 21 即可） |
| 本机只有 **JDK 11** | AGP 8.7 需要 17+ | 下载 OpenJDK 21；Adoptium 官方源被限速到 ~700 B/s，改**华为云镜像** 12 秒下完 192MB |
| Gradle 官方分发源在国内 **0 KB/s** | wrapper 卡在 SSL 读超时 | `gradle-wrapper.properties` 的 `distributionUrl` 换成 `repo.huaweicloud.com/gradle/...`（12 秒 130MB） |

### 17.4 诚实的限制

1. **桌面版没有内嵌 Python**：它找 `HARNESS_PYTHON` → 项目 `.venv` → PATH。要发给别人，得先用 PyInstaller 把后端打成 exe，再由 electron-builder 打进安装包——这步还没做，目前是"能自己用、不能分发"。
2. **手机版只能在家里的局域网用**：出门在外连不上。想随时用，得把 harness 部署到有公网地址的机器上（那就进入方案 C 的领地：多用户、鉴权、计量）。
3. **APK 是 debug 签名**：装自己手机没问题，上应用市场要正式签名 + 隐私政策。
4. **没做 iOS**：需要 Mac + Xcode。
5. 手机端目前没有"相机/文件/通知"这类原生能力——`Capacitor` 的价值就在这，加插件即可，但本期没需求。
