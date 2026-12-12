# 方案 C：多后端网关服务化（LiteLLM + 自研 Runtime + FastAPI）

> **一句话定位**：把"模型接入"和"Agent 运行时"彻底拆成两个进程。LiteLLM 网关统一收口 Ollama / vLLM / 商业 API 的路由、重试、限流、密钥与用量；上面一层自研 runtime 负责会话、循环、工具与沙箱；对外只暴露一个 OpenAI 兼容 + SSE 的服务。
> **适合**：多人/多项目共用一套模型、要求故障自动降级、需要按用户计量和审计的场景。
> **本期目标**：网关起得来、`/v1/models` 能看到本地 Ollama、客户端一条 SSE 请求就能流式对话；vLLM 作为同一列表里的第二个 model_name 随时插入。

---

## 1. 背景与本期范围

A 和 B 都把"模型接入"写在应用进程里。一旦出现下面任一情况，那层代码就得重写：

- 三个项目各连一遍 Ollama / vLLM，密钥和超时各写一套；
- vLLM 所在的 GPU 机器要滚动重启，希望自动降级到本地 Ollama 而不是报错；
- 想知道"上周谁烧了多少 token"；
- 想让每个使用者有自己的 key 和速率上限。

方案 C 用现成网关解决这些，runtime 只关心 agent 逻辑。代价是：多了一个进程、多了一份配置、多了一层网络跳转（约 1–3 ms 本地开销）。

---

## 2. 架构

```
┌──────────────────────────────────────────────────────────┐
│  客户端：CLI / Web / 第三方（纯 OpenAI 协议即可接入）        │
└───────────────────────────┬──────────────────────────────┘
                            │ POST /v1/chat  (SSE)
┌───────────────────────────▼──────────────────────────────┐
│  harness-api（FastAPI，自研）                              │
│  ├─ /v1/chat        流式对话（SSE，支持断线重连）           │
│  ├─ /v1/sessions    会话 CRUD                             │
│  ├─ /healthz        自身 + 下游网关探活                    │
│  ├─ runtime/        事件模型 · Agent 循环 · 上下文预算       │
│  ├─ tools/          注册表 · 沙箱执行器                     │
│  ├─ store/          SQLite→Postgres：runs / events        │
│  └─ obs/            OTel trace · Prometheus metrics       │
└───────────────────────────┬──────────────────────────────┘
                            │ OpenAI 兼容（模型名即逻辑别名）
┌───────────────────────────▼──────────────────────────────┐
│  LiteLLM Gateway（独立进程，:4000）                        │
│  · model_list 路由   · fallbacks / retries                │
│  · 虚拟 key / 预算 / RPM-TPM 限流                         │
│  · 统一 usage 记账  · 响应缓存（可选 Redis）               │
└──────┬─────────────────────────────────┬─────────────────┘
       │ ollama_chat/...                 │ hosted_vllm / openai/...
       ▼                                 ▼
  Ollama 127.0.0.1:11434            vLLM gpu:8000/v1
                                   云端商业 API
```

**关键设计**：runtime 只认 `model_name`（逻辑别名，如 `local-qwen`、`gpu-qwen`）。物理后端换了、加了一台 GPU、把本地换成本地 llama.cpp——runtime 一行不改。这是三个方案里唯一做到"接入层与业务层物理隔离"的。

---

## 3. 目录结构

```
harness/
├─ app/
│  ├─ main.py                  # FastAPI 入口
│  ├─ api/
│  │  ├─ chat.py               # SSE 端点
│  │  └─ sessions.py
│  ├─ runtime/
│  │  ├─ events.py             # TextDelta / ReasoningDelta / ToolCallDelta / Finish / Error
│  │  ├─ loop.py               # ReAct 循环 + 最大轮数 + 中断
│  │  ├─ context.py            # token 预算与裁剪
│  │  └─ llm.py                # 只写一个 openai 客户端，指向网关
│  ├─ tools/
│  │  ├─ registry.py
│  │  └─ sandbox.py            # subprocess / docker 隔离执行
│  ├─ store/
│  │  ├─ db.py
│  │  └─ schema.sql
│  └─ obs/
│     ├─ tracing.py            # OTel
│     └─ metrics.py            # ttft / tokens / error rate
├─ gateway/
│  └─ config.yaml              # LiteLLM 模型列表与路由策略
├─ deploy/
│  └─ docker-compose.yml
└─ models.env                  # 各后端密钥与地址
```

---

## 4. 网关配置：所有后端差异在这一处收口

```yaml
# gateway/config.yaml
model_list:
  - model_name: local-qwen                 # ← 逻辑别名，runtime 只用这个名字
    litellm_params:
      model: ollama_chat/qwen2.5:7b-instruct
      api_base: http://127.0.0.1:11434
      num_ctx: 8192                        # LiteLLM 会透传给 Ollama 原生接口
      keep_alive: 30m
    model_info:
      max_input_tokens: 8192               # 供 runtime 做上下文预算

  - model_name: gpu-qwen
    litellm_params:
      model: hosted_vllm/qwen2.5-7b        # 名字须等于 --served-model-name
      api_base: http://10.0.0.21:8000/v1
      api_key: os.environ/VLLM_API_KEY
    model_info:
      max_input_tokens: 32768

  - model_name: cloud-gpt
    litellm_params:
      model: openai/gpt-4o-mini
      api_key: os.environ/OPENAI_API_KEY

router_settings:
  routing_strategy: simple-shuffle         # 也可 latency-based-routing
  num_retries: 2
  timeout: 120
  fallbacks:
    - gpu-qwen: [local-qwen]               # GPU 挂了自动降级本地
    - local-qwen: [cloud-gpt]

litellm_settings:
  drop_params: true                        # 后端不认的参数自动丢弃，避免 400
  set_verbose: false
  request_timeout: 120
```

三件事只有网关能做到、A/B 都得自己写：**`fallbacks` 自动降级**、**`drop_params` 跨后端参数容错**、**统一 usage 记账**。

`drop_params: true` 尤其值钱：`num_ctx` 只有 Ollama 认、`chat_template_kwargs` 只有 vLLM 认，开这个开关后一份请求体可以打向任意后端而不报 400。

---

## 5. Runtime：只写一个 OpenAI 客户端

```python
# app/runtime/llm.py
import os
from openai import AsyncOpenAI

client = AsyncOpenAI(
    base_url=os.getenv("GATEWAY_BASE_URL", "http://127.0.0.1:4000/v1"),
    api_key=os.getenv("HARNESS_KEY", "sk-local"),   # 网关虚拟 key
)

async def stream_chat(model: str, messages, tools=None, **overrides):
    """所有后端走同一条路径；差异全部在网关配置里。"""
    stream = await client.chat.completions.create(
        model=model,                        # local-qwen / gpu-qwen / cloud-gpt
        messages=messages,
        tools=tools or None,
        stream=True,
        stream_options={"include_usage": True},
        **overrides,
    )
    async for chunk in stream:
        ch = chunk.choices[0] if chunk.choices else None
        if ch and ch.delta.content:
            yield TextDelta(ch.delta.content)
        if ch and getattr(ch.delta, "reasoning_content", None):
            yield ReasoningDelta(ch.delta.reasoning_content)
        for tc in (ch.delta.tool_calls or []) if ch else []:
            yield ToolCallDelta(index=tc.index, id=tc.id,
                                name=tc.function.name if tc.function else None,
                                args_delta=(tc.function.arguments or "") if tc.function else "")
        if chunk.usage:
            yield Usage(chunk.usage.prompt_tokens, chunk.usage.completion_tokens)
```

对比方案 A：这里不需要两个 Provider 类，也不需要自己解析 SSE——`openai` SDK 负责协议，网关负责后端差异。**代价是把 `num_ctx` 这类细节交给了网关配置的正确性。**

---

## 6. 服务化的四个必须项

### 6.1 流式端点（SSE）与断线重连

```
GET/POST /v1/chat
Content-Type: text/event-stream
id: <event_seq>            ← 每条事件带递增序号
data: {"type":"text_delta","text":"你"}
```

runtime 把每条事件写入 `events` 表（append-only），客户端带 `Last-Event-ID` 重连时回放。这是"网页刷新不丢回答"的唯一低成本做法，A/B 都缺。

### 6.2 并发与背压

vLLM 自己会做 continuous batching，但 harness 侧必须限流，否则一次压测就把 GPU 打满、首 token 延迟起飞：

- 每个 model_name 一个 `asyncio.Semaphore(max_inflight)`；
- 队列等待超过阈值直接返回 429，而不是无限排队；
- 客户端断开必须 abort 上游请求（vLLM 支持 disconnect 后释放 KV cache，否则显存泄漏）。

### 6.3 工具沙箱

方案 C 一旦对外提供服务，工具执行就是最大攻击面。最低要求：独立进程 + 工作目录白名单 + 超时 + 输出长度上限；进一步用容器隔离。**这一层别自己造，用 `subprocess` + 限制即可，但要显式设超时。**

### 6.4 观测

| 指标 | 用途 |
| --- | --- |
| TTFT（首 token 延迟） | 本地 7B 与 vLLM 集群体验差异的主要来源 |
| tokens/s、prompt/completion 分布 | 容量规划、上下文是否被误截断 |
| 每后端错误率 / 429 比例 | 判断 fallback 是否被频繁触发 |
| 工具调用成功率与平均轮数 | 小模型能力评估的第一手数据 |

trace 粒度建议：`run`（一次用户输入）→ `llm_call`（每轮）→ `tool_call`（每次执行），三层 span。LiteLLM 原生支持 OTel callback，可直接上报到 Phoenix / Jaeger / Langfuse。

---

## 7. 部署

```yaml
# deploy/docker-compose.yml（示意）
services:
  gateway:
    image: ghcr.io/berriai/litellm:main-latest
    command: ["--config", "/app/config.yaml", "--port", "4000"]
    volumes: ["./gateway/config.yaml:/app/config.yaml"]
    ports: ["4000:4000"]
    environment:
      - VLLM_API_KEY=${VLLM_API_KEY}
      - OPENAI_API_KEY=${OPENAI_API_KEY}
    # 注意：容器内 127.0.0.1 不是宿主机，接本地 Ollama 要用
    # host.docker.internal:11434（Win/Mac）或宿主机内网 IP（Linux）
    extra_hosts: ["host.docker.internal:host-gateway"]

  harness:
    build: .
    ports: ["8080:8080"]
    environment:
      - GATEWAY_BASE_URL=http://gateway:4000/v1
    depends_on: [gateway]
```

**最容易踩的坑**：容器里的 `127.0.0.1:11434` 指向容器自己，连不到宿主机 Ollama。要么用 `host.docker.internal`，要么让网关也跑在宿主机上。这一步不写清楚，M0 一定卡住。

---

## 8. 里程碑

| 阶段 | 交付 | 验收标准 |
| --- | --- | --- |
| **M0** | 网关 + `local-qwen` 配置 + `curl /v1/chat/completions` | 命令行 `curl` 能流式拿到本地 Ollama 的中文回答 |
| **M1** | FastAPI `/v1/chat` SSE + 会话表 + 事件表 | 客户端断开重连能续上输出，会话可回看 |
| **M2** | `gpu-qwen` 接入 + `fallbacks` + 并发信号量 | 关掉 vLLM，请求自动降级到本地且日志可见 |
| **M3** | 工具注册表 + 沙箱执行 + ReAct 循环 | 工具超时被正确中断，不会拖死整个 run |
| **M4** | OTel trace + Prometheus + 金标集回归 | 每次 run 可查 TTFT/token/工具轨迹，回归出通过率 |

---

## 9. 风险与规避

| 风险 | 后果 | 规避 |
| --- | --- | --- |
| 容器网络看不到宿主机 Ollama | M0 直接卡死 | 用 `host.docker.internal` 或让网关跑宿主机 |
| 网关成为单点 | 网关挂则全部不可用 | `--num_workers` 多进程 + 进程守护；或 runtime 内嵌 Router 作为降级路径 |
| 多一跳网络 | TTFT 增加 1–3 ms（本地） | 可接受；延迟敏感时用 SDK 内嵌模式（见 §12） |
| `model_name` 与 `--served-model-name` 不一致 | vLLM 返回 404 model not found | 启动校验 `/v1/models` 列表 |
| 参数不兼容 | 换后端就 400 | `drop_params: true` |
| 工具执行无隔离 | 任意命令执行 | 沙箱 + 超时 + 路径白名单 |
| 虚拟 key / 预算配错 | 全局限流误伤 | 先在单 key 上调通再开多租户 |

---

## 10. 与其他两个方案的关系

| 维度 | A 轻量自研 | B 框架封装 | C 网关服务化 |
| --- | --- | --- | --- |
| 代码量 | 约 1200 行 | 约 600 行 | 约 3000 行 + 运维配置 |
| 可控性 | ★★★★★ | ★★★☆☆ | ★★★★☆ |
| 上手速度 | ★★★☆☆ | ★★★★★ | ★★☆☆☆ |
| 多后端 / 降级 | 自建 | 依赖框架 | **★★★★★ 现成** |
| 多租户 / 计量 | 无 | 无 | **★★★★★** |
| 运维复杂度 | 低（单进程） | 低 | **高（多进程 + 配置）** |
| 适合阶段 | 学习 / 深度定制 | 快速验证 agent 逻辑 | **多人共用 / 上线** |

**本方案的立场**：C 不是"更高级的 A"，而是**不同问题的答案**。单人本地玩，C 是负收益（为了调一个模型起两个进程）。一旦有第二个人要用、或者有第二台 GPU 机器，C 的性价比立刻反超。

---

## 11. 增量演进路径（推荐实际操作顺序）

不必一次上齐。可以按这个顺序叠加，每一步都保持可运行：

1. 先用**方案 A 的 Provider 层**跑通本地对话（0 依赖、可调试）；
2. 把 Provider 里的 `base_url` 指向 LiteLLM 网关 → 代码不变，直接获得 fallback 与记账；
3. 把 CLI 换成 FastAPI SSE → 变成服务；
4. 加工具沙箱 → 变成真正的 agent；
5. 加 OTel + 金标集 → 变成可运维的 harness。

这条路径的好处：A 的适配层在 C 里依然是被复用的资产，前期投入不浪费。

---

## 12. 两种部署形态的取舍

| 形态 | 说明 | 何时选 |
| --- | --- | --- |
| **C1：网关独立进程**（本文主线） | LiteLLM Proxy 独立跑，runtime 走 HTTP | 多项目共用、要独立扩缩容、要好限流 |
| **C2：SDK 内嵌**（`litellm.Router` 在 runtime 进程内） | 少一跳网络、少一个部署单元 | 单体服务、延迟敏感、后端数量少 |

C2 只需把 `gateway/config.yaml` 的 `model_list` 直接交给 `Router`，其余 runtime 代码完全一致——这也是为什么 §5 里 runtime 只依赖"OpenAI 兼容接口"这一件事。
