# 方案 B：Agent 框架封装（LangGraph 主线 / pydantic-ai 备选）

> **一句话定位**：不自研循环，把 Ollama 与 vLLM 都当作「OpenAI 兼容的 ChatModel」注册进成熟 Agent 框架，由框架提供状态机、工具调用、检查点、事件流。
> **适合**：只想快速验证 agent 业务逻辑（工具、分支、人工介入、多轮状态），不愿意在协议适配和循环控制上花时间。
> **本期目标**：用框架自带的 chat 能力接本地 Ollama 跑通流式对话，且不改代码就能切 vLLM。

---

## 1. 背景与本期范围

harness 的骨架是「状态 → 调模型 → 解析工具调用 → 执行工具 → 回填 → 再调模型 → 直到收敛」。这段循环写起来不难，写**对**很难：中断恢复、并发分支、人工审核、流式事件透出、检查点版本。

方案 B 的交易是：**用框架的成熟度换自研的掌控度**。本期只用框架最薄的一层（单节点对话），但保留了后续直接长出 ReAct、子图、Human-in-the-loop 的能力。

框架二选一：

| 框架 | 优势 | 劣势 |
| --- | --- | --- |
| **LangGraph（主线）** | 图状态机 + Checkpointer 持久化 + `astream_events` 细粒度事件 + 生态最全 | 依赖树大、抽象层深、调试栈长 |
| **pydantic-ai（备选）** | 类型安全、代码量最小、`run_stream` 语义干净 | 状态编排能力弱于 LangGraph，复杂分支要自己写 |

本期以 LangGraph 为主线写，pydantic-ai 给出等价骨架供对比。

---

## 2. 架构

```
┌─────────────────────────────────────────────┐
│ CLI / FastAPI 入口                           │
└──────────────────┬──────────────────────────┘
                   │ graph.astream_events(stream_mode="messages")
┌──────────────────▼──────────────────────────┐
│ LangGraph StateGraph                        │
│  ┌────────────┐   ┌──────────────────────┐  │
│  │ agent 节点  │──▶│ tools 节点(ToolNode) │  │
│  └────────────┘◀──└──────────────────────┘  │
│  state: {messages: [...]}                   │
│  checkpointer: MemorySaver → SqliteSaver    │
└──────────────────┬──────────────────────────┘
                   │ BaseChatModel.invoke / .astream
┌──────────────────▼──────────────────────────┐
│ LLM 工厂（本项目唯一需要自己写的层）          │
│  ollama  → langchain_ollama.ChatOllama      │
│  vllm/云 → langchain_openai.ChatOpenAI      │
└──────────────────┬──────────────────────────┘
        ┌──────────┴──────────┐
        ▼                     ▼
   Ollama :11434         vLLM :8000/v1
```

**核心认识**：框架已经把 Agent 循环做完了，本方案真正要写的只有两件事——**LLM 工厂**和**流式事件的翻译**。前者决定能不能接上本地模型，后者决定终端体验。

---

## 3. 目录结构

```
app/
├─ llm/
│  ├─ factory.py         # 按 models.yaml 造 ChatModel
│  └─ models.yaml
├─ graph/
│  ├─ build.py           # create_react_agent / 自定义 StateGraph
│  └─ state.py           # MessagesState 扩展（session 元信息）
├─ tools/
│  └─ registry.py        # @tool 装饰的函数集合
├─ memory/
│  └─ checkpointer.py    # MemorySaver / SqliteSaver 切换
├─ server.py             # FastAPI + SSE（可选）
└─ cli.py                # REPL
```

依赖：`langgraph`、`langchain-core`、`langchain-ollama`、`langchain-openai`、`pyyaml`。

---

## 4. LLM 工厂：本方案唯一的关键代码

这是全篇最重要的 30 行。**Ollama 与 vLLM 在框架里走两条完全不同的类**，因为 `langchain-ollama` 才能把 `num_ctx` 传进原生协议。

```python
# app/llm/factory.py
from langchain_core.language_models import BaseChatModel
from langchain_ollama import ChatOllama
from langchain_openai import ChatOpenAI

def build_model(cfg: dict) -> BaseChatModel:
    if cfg["kind"] == "ollama":
        return ChatOllama(
            model=cfg["model"],
            base_url=cfg["base_url"],          # http://127.0.0.1:11434
            num_ctx=cfg.get("context_window", 8192),   # ← 只有这个类能传
            temperature=cfg.get("temperature", 0.7),
            num_predict=cfg.get("max_tokens", 2048),
            keep_alive=cfg.get("keep_alive", "30m"),
            reasoning=cfg.get("thinking", False),      # qwen3 思考开关
        )

    # vLLM 与云端商业 API 走同一套 OpenAI 兼容协议
    return ChatOpenAI(
        model=cfg["model"],                    # 必须等于 vLLM 的 --served-model-name
        base_url=cfg["base_url"],              # http://gpu:8000/v1
        api_key=cfg.get("api_key", "EMPTY"),
        temperature=cfg.get("temperature", 0.7),
        max_tokens=cfg.get("max_tokens", 2048),
        stream_usage=True,                     # 让 vLLM 回 usage
        extra_body=cfg.get("extra_body"),      # 透传 chat_template_kwargs 等私有参数
    )
```

**为什么必须分两个类**：`ChatOpenAI` 指向 Ollama 的 `/v1` 也能跑通，但 `num_ctx` 无处安放，上下文会掉回默认值。这是本方案唯一一处「必须区分类」的地方，也是踩坑率最高的地方。

---

## 5. Agent 图与流式

### 5.1 最小图（本期）

```python
# app/graph/build.py
from langgraph.prebuilt import create_react_agent
from langgraph.checkpoint.memory import MemorySaver
from app.llm.factory import build_model
from app.tools.registry import TOOLS

def build_graph(cfg: dict):
    return create_react_agent(
        model=build_model(cfg),
        tools=TOOLS,                      # 本期传空列表即可
        prompt=cfg.get("system_prompt", "你是一个简洁、准确的中文助手。"),
        checkpointer=MemorySaver(),       # 用 thread_id 区分会话
    )
```

`create_react_agent` 已经把「模型调用 → 工具执行 → 回填 → 再调用」的循环封好了，`recursion_limit` 控制最大轮数。

### 5.2 流式：只保留需要的事件

框架吐的事件很多（每个节点、每次 LLM 调用、每个 token 都在里面），直接打印会刷屏。必须只挑 `messages` 流中的 LLM token：

```python
async for ev in graph.astream_events(
    {"messages": [("user", user_input)]},
    config={"configurable": {"thread_id": session_id}, "recursion_limit": 25},
    version="v2",
):
    if ev["event"] != "on_chat_model_stream":
        continue
    chunk = ev["data"]["chunk"]
    if getattr(chunk, "content", None):
        print(chunk.content, end="", flush=True)   # 正文
    # qwen3 / deepseek-r1 的思考内容在 additional_kwargs.reasoning_content
    reasoning = (chunk.additional_kwargs or {}).get("reasoning_content")
    if reasoning:
        render_dim(reasoning)                       # 灰色弱化显示
```

### 5.3 会话隔离

LangGraph 的 `thread_id` 就是会话 ID，`checkpointer` 自动保存每一步的 state。换成 `SqliteSaver` 之后，进程重启也能续上历史——这一点是方案 B 相对方案 A 最省事的地方。

---

## 6. 配置

```yaml
# app/llm/models.yaml
default: local-ollama
backends:
  - id: local-ollama
    kind: ollama
    base_url: http://127.0.0.1:11434
    model: qwen2.5:7b-instruct
    context_window: 8192
    temperature: 0.7
    keep_alive: 30m
    system_prompt: 你是一个简洁、准确的中文助手。

  - id: gpu-vllm
    kind: openai
    base_url: http://10.0.0.21:8000/v1
    api_key: ${VLLM_API_KEY}
    model: qwen2.5-7b
    temperature: 0.7
    extra_body: { chat_template_kwargs: { enable_thinking: false } }

  - id: cloud-openai
    kind: openai
    base_url: https://api.openai.com/v1
    api_key: ${OPENAI_API_KEY}
    model: gpt-4o-mini
```

---

## 7. 工具调用：两种写法的差别要提前知道

```python
# app/tools/registry.py
from langchain_core.tools import tool

@tool
def read_file(path: str) -> str:
    """读取工作区内指定文本文件的内容。path 为相对路径。"""
    ...
    return content

TOOLS = [read_file]
```

`@tool` 会从 **docstring + 类型注解** 自动生成 JSON Schema。本地小模型（7B 级）对这套 schema 的遵循度明显低于云端大模型，所以工具描述要写短、参数要少、必填项优先。这一点在三个方案里都一样，但框架会让你误以为"声明了就能用"。

---

## 8. 里程碑

| 阶段 | 交付 | 验收标准 |
| --- | --- | --- |
| **M0** | `factory.py` + `create_react_agent(tools=[])` + CLI 流式 | 本地 Ollama 逐字输出中文，`thread_id` 多轮记忆正常 |
| **M1** | 双 kind 配置 + `/model` 切换 + 启动探测 | 一次会话内切到 vLLM 继续对话，历史不丢 |
| **M2** | `@tool` 工具集 + `recursion_limit` 调优 + 工具错误回填 | 模型能读文件并基于内容作答，工具报错不中断图 |
| **M3** | `SqliteSaver` + 会话列表/恢复 + 消息裁剪 | 重启进程能续会话，历史不无限增长 |
| **M4** | `astream_events` → LangSmith/OTel 上报 | 每次调用的 token、耗时、工具轨迹可查 |

---

## 9. 风险与规避

| 风险 | 后果 | 规避 |
| --- | --- | --- |
| 用 `ChatOpenAI` 指 Ollama | `num_ctx` 传不进，长对话静默截断 | 强制区分 `kind: ollama` / `kind: openai` |
| 框架抽象泄漏 | 想改底层请求（如自定义 tool parser）时无处下手 | 预留自定义 `httpx` client 注入点 |
| 依赖树大、版本耦合 | 升级 langchain 引发连锁 break | 锁死 minor 版本，禁用自动升级 |
| 事件流刷屏 | 终端被内部节点日志淹没 | 只消费 `on_chat_model_stream` |
| 小模型工具调用不稳 | 参数 JSON 缺字段 / 幻觉函数名 | 工具数量 ≤ 5、参数 ≤ 3、加 `handle_tool_errors` |
| 调试栈深 | 出错栈有 20 层框架代码 | 打开 `LANGCHAIN_VERBOSE` 只在本地，生产关 |

---

## 10. 与其他两个方案的关系

| 维度 | A 轻量自研 | B 框架封装 | C 网关服务化 |
| --- | --- | --- | --- |
| 代码量 | 约 1200 行 | **约 600 行** | 约 3000 行 + 运维配置 |
| 可控性 | ★★★★★ | ★★★☆☆ | ★★★★☆ |
| 上手速度 | ★★★☆☆ | **★★★★★** | ★★☆☆☆ |
| 状态/持久化 | 自建 | **框架自带 Checkpointer** | 自建 + 数据库 |
| 工具调用 | 自建 ReAct | **预置 `create_react_agent`** | 自建 |
| 协议细节掌控 | ★★★★★ | ★★☆☆☆（被 SDK 屏蔽） | ★★★☆☆ |
| 适合阶段 | 学习 / 深度定制 | **快速验证 agent 逻辑** | 多人共用 / 上线 |

**本方案的立场**：如果你的目标是"尽快看到 agent 跑起来、并且长得出复杂编排"，B 最优。代价是把协议层的控制权交出去了——一旦要在 vLLM 上做前缀缓存复用、自定义 tool parser、或精细控制请求体，就得穿透框架改源码，那时会想回到方案 A。

---

## 附：pydantic-ai 等价骨架（备选）

```python
from pydantic_ai import Agent
from pydantic_ai.models.openai import OpenAIModel
from pydantic_ai.providers.openai import OpenAIProvider

model = OpenAIModel(
    "qwen2.5-7b",
    provider=OpenAIProvider(base_url="http://10.0.0.21:8000/v1", api_key="EMPTY"),
)
agent = Agent(model, system_prompt="你是一个简洁、准确的中文助手。")

async def chat(text: str) -> None:
    async with agent.run_stream(text) as result:
        async for delta in result.stream_text(delta=True):
            print(delta, end="", flush=True)

# 工具：用装饰器注册，参数走类型注解
@agent.tool_plain
def read_file(path: str) -> str:
    "读取工作区内指定文本文件的内容"
    ...
```

差别：pydantic-ai 没有图/检查点概念（多轮要自己维护 `message_history`），但类型校验更严、代码更短。若确定不做复杂编排，可以直接用它替代 LangGraph。
