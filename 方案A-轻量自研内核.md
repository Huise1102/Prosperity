# 方案 A：轻量自研内核（Zero-Framework Harness）

> **一句话定位**：不引入任何 Agent 框架，用 `httpx` 直接对接 Ollama 原生协议与 OpenAI 兼容协议，自己实现一层的 Provider 抽象 + 事件流 + ReAct 循环。
> **适合**：想彻底搞懂 harness 每一行在干什么、后续要针对 vLLM 做深度定制（前缀缓存、投机解码、自定义 tool parser）的团队。
> **本期目标**：`python -m harness chat` 直连本地 Ollama，流式对话可用；同一份代码改一行配置即可切到 vLLM。

---

## 1. 背景与本期范围

要造的是一个 **agent harness**：模型只是被驱动的执行器，harness 负责「上下文怎么拼、工具怎么给、循环怎么停、状态怎么存、错误怎么兜」。

本期只做第一层能力：**能连本地模型并流式对话**。但架构必须提前为后续能力留好插槽：

| 能力 | 本期 | 后续 |
| --- | --- | --- |
| 流式对话 | ✅ 必须 | — |
| 多后端切换（Ollama / vLLM / 云端 API） | ✅ 配置化 | 加更多后端 |
| 工具调用（tool calling） | 结构预留 | M2 落地 |
| 会话持久化 | 内存 | M3 落 SQLite |
| 观测 / 评测 | 结构化日志 | M4 |

**关键判断**：本地 Ollama 与云端 vLLM 的差异不在"能不能调通"，而在 **上下文长度控制、工具调用协议、流式分片格式、思考内容字段** 这四处。方案 A 的价值就是把四处差异全部收敛到一个 `Provider` 接口后面，不让它们泄漏到业务层。

---

## 2. 架构

```
┌────────────────────────────────────────────────────┐
│  CLI / REPL  (chat.py)                             │
│  · 多轮输入  · /model 切换  · /clear  · /exit       │
└───────────────────────┬────────────────────────────┘
                        │  AsyncIterator[Event]
┌───────────────────────▼────────────────────────────┐
│  Harness Core                                       │
│  ┌──────────────┐ ┌──────────────┐ ┌─────────────┐ │
│  │ Session      │ │ Prompt       │ │ Tool        │ │
│  │ (消息历史)    │ │ Builder      │ │ Registry    │ │
│  └──────────────┘ └──────────────┘ └─────────────┘ │
│  ┌──────────────────────────────────────────────┐  │
│  │ Agent Loop（本期只跑一轮，M2 起 ReAct 多轮）   │  │
│  └──────────────────────────────────────────────┘  │
└───────────────────────┬────────────────────────────┘
                        │  Provider.chat(messages, tools, stream) -> AsyncIterator[Event]
┌───────────────────────▼────────────────────────────┐
│  Provider Layer                                     │
│  ┌────────────────┐ ┌────────────────┐ ┌─────────┐ │
│  │ OllamaNative   │ │ OpenAICompat   │ │ Mock    │ │
│  │ /api/chat      │ │ /v1/chat/...   │ │ (测试)  │ │
│  │ NDJSON 流       │ │ SSE 流         │ │         │ │
│  └────────────────┘ └────────────────┘ └─────────┘ │
└───────────────────────┬────────────────────────────┘
                        │ httpx
        ┌───────────────┴────────────────┐
        ▼                                ▼
  Ollama  127.0.0.1:11434          vLLM  gpu-host:8000
```

**为什么是"原生 + 兼容"双 Provider，而不是只写一个 OpenAI 兼容客户端？**
因为 Ollama 的 `/v1/chat/completions` 兼容层是有损的：`num_ctx` 传不进去、部分版本的流式 `tool_calls` 不完整、思考内容字段与 vLLM 不一致。只走兼容层，长对话会在 4K 上下文处静默"失忆"，这是最常见也最难查的坑。

---

## 3. 目录结构

```
harness/
├─ __init__.py
├─ __main__.py           # python -m harness chat
├─ config.py             # 读 models.yaml，环境变量插值
├─ events.py             # 统一事件模型（dataclass）
├─ messages.py           # 内部消息模型 + 与各后端格式互转
├─ session.py            # 会话历史、截断策略
├─ providers/
│  ├─ base.py            # Provider 抽象基类
│  ├─ ollama_native.py   # NDJSON 流
│  ├─ openai_compat.py   # SSE 流（vLLM / 云 API 共用）
│  └─ mock.py            # 离线单测用，无网络
├─ cli.py                # REPL：多轮、流式打印、Ctrl+C 取消
└─ models.yaml
```

依赖只有两个：`httpx`、`pyyaml`（可选 `rich` 做终端渲染）。**没有 SDK、没有框架**，升级风险为零。

---

## 4. 统一抽象

### 4.1 事件模型

所有后端都必须归一化成同一串事件。业务层只认这些，不认 provider。

```python
# events.py
from dataclasses import dataclass

@dataclass
class TextDelta:      text: str                      # 正常回答增量
@dataclass
class ReasoningDelta: text: str                      # 思考链增量（qwen3 / deepseek-r1）
@dataclass
class ToolCallDelta:  index: int; id: str | None; name: str | None; args_delta: str
@dataclass
class Usage:          prompt_tokens: int; completion_tokens: int
@dataclass
class Finish:         reason: str                    # stop | length | tool_calls | aborted
```

`ToolCallDelta` 保留 `index` 字段，因为流式返回的 tool_calls 是**分片且按 index 合并**的，两边协议都是如此，只是字段位置不同。

### 4.2 Provider 接口

```python
# providers/base.py
from abc import ABC, abstractmethod
from typing import AsyncIterator, Sequence
from ..events import Event
from ..messages import Message, ToolSpec

class Provider(ABC):
    name: str
    context_window: int

    @abstractmethod
    def chat(
        self,
        messages: Sequence[Message],
        *,
        tools: Sequence[ToolSpec] | None = None,
        stream: bool = True,
        overrides: dict | None = None,   # temperature / max_tokens 临时覆盖
    ) -> AsyncIterator[Event]: ...

    @abstractmethod
    async def health(self) -> tuple[bool, list[str]]:
        """返回 (可用, 该后端当前可用的模型列表)"""
```

`health()` 是刻意设计的：启动时打一次 `GET /v1/models`（Ollama 也有 `GET /api/tags`），能把「服务没起」「模型名写错」在进入对话前就报出来，而不是让用户对着一句空回答猜。

---

## 5. 模型接入层：两边的关键差异与适配

### 5.1 能力对照

| 维度 | Ollama（本地） | vLLM（云端 GPU） | 云端商业 API |
| --- | --- | --- | --- |
| 原生协议 | `POST /api/chat`，**NDJSON** 行流 | `POST /v1/chat/completions`，**SSE** | SSE |
| 上下文窗口 | 请求级 `options.num_ctx`（默认远小于模型上限，历史版本 2048，较新 4096） | **部署期** `--max-model-len`，请求改不了 | 模型固定 |
| 超长请求 | 超出长度静默截断 | 返回 400（`max_tokens` 超剩余长度） | 400/413 |
| 工具调用 | `/api/chat` 支持；`/v1` 兼容层支持不全 | 需启动加 `--enable-auto-tool-choice --tool-call-parser hermes` | 原生支持 |
| 思考内容 | 原生 `message.thinking` | `reasoning_content`（需 `--reasoning-parser`） | `reasoning_content` / 无 |
| 鉴权 | 无（本地） | `--api-key` 可选 | 必须 |
| 常驻策略 | `keep_alive` 控制卸模时间 | 权重常驻，靠显存 | 无感 |
| 取消 | 断开连接即停 | 断开连接 vLLM 会 abort 请求、释放 KV cache | 断开即停 |

### 5.2 Ollama 适配（走原生）

```python
# providers/ollama_native.py （核心片段）
payload = {
    "model": self.model,
    "messages": [m.to_ollama() for m in messages],
    "stream": True,
    "options": {
        "num_ctx": self.context_window,       # ← 兼容层传不进来，只有原生能传
        "temperature": cfg.temperature,
        "num_predict": cfg.max_tokens,
    },
    "keep_alive": cfg.keep_alive,             # "30m" / -1 常驻
}
if tools:
    payload["tools"] = [t.to_ollama() for t in tools]

async with self._client.stream("POST", f"{self.host}/api/chat", json=payload) as r:
    r.raise_for_status()
    async for line in r.aiter_lines():
        if not line.strip():
            continue
        obj = json.loads(line)                # NDJSON：一行一个完整 JSON
        msg = obj.get("message") or {}
        if msg.get("thinking"):
            yield ReasoningDelta(msg["thinking"])
        if msg.get("content"):
            yield TextDelta(msg["content"])
        for tc in msg.get("tool_calls") or []:
            yield ToolCallDelta(index=tc.get("index", 0),
                                id=tc.get("id"), name=(tc["function"]["name"]),
                                args_delta=(tc["function"]["arguments"] or ""))
        if obj.get("done"):
            yield Usage(obj.get("prompt_eval_count", 0), obj.get("eval_count", 0))
            yield Finish(obj.get("done_reason", "stop"))
            break
```

### 5.3 OpenAI 兼容适配（vLLM / 云 API 共用）

```python
# providers/openai_compat.py （核心片段）
payload = {
    "model": self.model,
    "messages": [m.to_openai() for m in messages],
    "stream": True,
    "stream_options": {"include_usage": True},   # 拿 usage，vLLM 支持
    "temperature": cfg.temperature,
}
if tools:
    payload["tools"] = [t.to_openai() for t in tools]

async with self._client.stream("POST", f"{self.base_url}/chat/completions",
                               json=payload, headers=self._headers) as r:
    r.raise_for_status()
    async for line in r.aiter_lines():
        if not line.startswith("data:"):
            continue
        data = line[5:].strip()
        if data == "[DONE]":
            break
        chunk = json.loads(data)
        for ch in chunk.get("choices", []):
            d = ch.get("delta") or {}
            if d.get("reasoning_content"):
                yield ReasoningDelta(d["reasoning_content"])
            if d.get("content"):
                yield TextDelta(d["content"])
            for tc in d.get("tool_calls") or []:
                fn = tc.get("function") or {}
                yield ToolCallDelta(index=tc.get("index", 0), id=tc.get("id"),
                                    name=fn.get("name"), args_delta=fn.get("arguments") or "")
            if ch.get("finish_reason"):
                yield Finish(ch["finish_reason"])
        if chunk.get("usage"):
            yield Usage(chunk["usage"]["prompt_tokens"], chunk["usage"]["completion_tokens"])
```

**这一层刻意只做"搬运"，不做"理解"**：`reasoning_content`、`top_k`、`chat_template_kwargs` 这类 vLLM 私有参数统一走 `overrides` 透传，不进核心模型，避免污染抽象。

---

## 6. 配置

```yaml
# models.yaml
default: local-ollama

backends:
  - id: local-ollama
    kind: ollama-native
    base_url: http://127.0.0.1:11434
    model: qwen2.5:7b-instruct          # 换成 ollama list 里实际存在的
    context_window: 8192
    temperature: 0.7
    max_tokens: 2048
    keep_alive: 30m

  - id: gpu-vllm
    kind: openai-compat
    base_url: http://10.0.0.21:8000/v1
    api_key: ${VLLM_API_KEY}
    model: qwen2.5-7b                   # 必须等于 --served-model-name
    context_window: 32768
    temperature: 0.7

  - id: cloud-openai
    kind: openai-compat
    base_url: https://api.openai.com/v1
    api_key: ${OPENAI_API_KEY}
    model: gpt-4o-mini
    context_window: 128000
```

切换后端不改代码：`harness chat --backend gpu-vllm`。

---

## 7. 会话与上下文管理（本期必做，不做会踩坑）

1. **按 token 预算截断，而不是按轮数**。每轮请求前用 `context_window - max_tokens - 工具定义开销` 算出可用窗口，从最老的非 system 消息开始成对丢弃（user 与 assistant 一起丢，不能丢半个 tool 对，否则后端直接 400）。
2. **system 消息永不截断**，且始终放首位。
3. **保留最近 N 轮的原文**，更早的内容本期直接丢弃；M3 再做摘要压缩。
4. **中文编码**：Windows 控制台跑流式很容易在中文上断成方块，启动脚本里固定 `PYTHONIOENCODING=utf-8`，或 `chcp 65001`。
5. **Ctrl+C 必须能中断上游**：`asyncio` 任务取消时确保 `httpx` 的 stream context 被关闭，否则 Ollama 会继续生成、vLLM 会继续占 KV cache。

---

## 8. 里程碑

| 阶段 | 交付 | 验收标准 |
| --- | --- | --- |
| **M0** | `Provider` 抽象 + Ollama 原生流式 + CLI REPL | 能在终端逐字流式输出中文，多轮记住上下文 |
| **M1** | `openai_compat` Provider + `models.yaml` + `/model` 热切换 + `health()` | 同一进程内从 Ollama 切到 vLLM 对话不重启 |
| **M2** | Tool Registry + ReAct 循环（最多 N 轮）+ 工具结果回填 | 模型能调用一个本地 `read_file` 工具并基于结果作答 |
| **M3** | SQLite 会话持久化 + 摘要压缩 + 会话恢复 | 关掉进程再进，能续上历史 |
| **M4** | 结构化 trace（每轮耗时/首 token 延迟/token 数）+ 离线金标集回归 | 一条命令跑完 20 条用例并输出通过率 |

---

## 9. 风险与规避

| 风险 | 后果 | 规避 |
| --- | --- | --- |
| 只走 Ollama `/v1` 兼容层 | `num_ctx` 失配，长对话静默丢历史 | **强制走原生 `/api/chat`**，这是本方案的核心选择 |
| 模型名写错 / 服务未启动 | 报错信息含糊 | 启动时 `health()` 探测并列出可用模型 |
| vLLM `max_tokens` 超剩余长度 | 请求 400 | 请求前按 `context_window` 做预算，留 10% 余量 |
| 工具调用分片未合并 | 参数 JSON 解析失败 | 按 `index` 累积 `args_delta` 后再 `json.loads` |
| 自研 SSE/NDJSON 解析 | 边界 bug（跨行分片、空 keep-alive 行） | `mock` Provider + 离线抓包回放做单测 |
| 无框架 → 重复造轮子 | 多后端、重试、限流都要自己写 | 明确接受：本方案换的就是"零魔法" |

---

## 10. 与其他两个方案的关系

| 维度 | A 轻量自研 | B 框架封装 | C 网关服务化 |
| --- | --- | --- | --- |
| 代码量 | 约 1200 行 | 约 600 行 | 约 3000 行 + 运维配置 |
| 可控性 | ★★★★★ | ★★★☆☆ | ★★★★☆ |
| 上手速度 | ★★★☆☆ | ★★★★★ | ★★☆☆☆ |
| 多后端能力 | 自建 | 依赖框架 | ★★★★★（LiteLLM 现成） |
| 协议细节掌控 | ★★★★★（原生+兼容双写） | ★★☆☆☆（SDK 屏蔽） | ★★★☆☆ |
| 适合阶段 | 学习 / 深度定制 | 快速验证产品逻辑 | 多人共用 / 上线 |

**本方案的立场**：harness 的本质是「循环 + 上下文 + 工具」，这三件事都不复杂，复杂的是各家推理引擎的协议差异。自研一层薄薄的适配器，比读透一个框架的内部实现更省时间，也更容易在 vLLM 上做性能特化。
