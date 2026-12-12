# Prosperity Harness

一个可切换后端的最小 Agent Harness：**本机 Ollama / AutoDL 上的 vLLM / 云端 OpenAI 兼容 API**，同一套 Provider 抽象、同一串事件流、同一个网页。

```
浏览器 (React) ──SSE──> FastAPI ──> Provider ──httpx──> Ollama / vLLM / API
```

## 为什么这么设计

| 决策 | 原因 |
| --- | --- |
| 只分两个 `kind`：`ollama-native` / `openai-compat` | AutoDL 的 vLLM 和 DeepSeek API 是同一个类，只有 `base_url` 不同；本地/云端是配置属性，不是代码分支 |
| 本地走 Ollama **原生** `/api/chat` | `/v1` 兼容层传不进 `num_ctx`，长对话会静默丢历史 |
| SSE 用 `fetch` + `ReadableStream` 手解析 | `EventSource` 只支持 GET，带不了请求体；40 行解析器换零依赖 |
| 前端产物由 FastAPI 托管 | 交付时只起一个进程，`pnpm build` 一次即可 |
| 思考内容有 `ThinkSplitter` | 本项目的 vLLM 没开 `--reasoning-parser`，Qwen3 的 `<think>` 会混进正文 |

## 目录

```
backend/            FastAPI + 事件流 + SQLite
  app/core/         配置、事件模型、类型、错误
  app/providers/    ollama_native / openai_compat / think_split
  app/agent/        上下文预算、循环（M3 换 ReAct）
  app/api/          health / models / sessions / chat(SSE)
frontend/           Vite + React + TS（无第三方 UI 库）
models.yaml         模型清单（加后端 = 加 YAML）
scripts/            隧道、冒烟测试
harness方案.md      设计与里程碑
```

## 快速开始

```powershell
# 1) 后端依赖
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r backend\requirements.txt

# 2) 前端依赖 + 构建
cd frontend
pnpm install
pnpm build
cd ..

# 3) 配置
Copy-Item .env.example .env        # 填 AutoDL/DeepSeek 的地址与密钥（可选）

# 4) 起服务（单进程，同时托管前端）
cd backend
..\.venv\Scripts\python.exe -m uvicorn app.main:app --port 8000
```

打开 <http://127.0.0.1:8000> 即可对话。

开发模式（前端热更新）：

```powershell
cd frontend; pnpm dev            # http://127.0.0.1:5173，/api 自动代理到 8000
cd backend;  ..\.venv\Scripts\python.exe -m uvicorn app.main:app --reload --port 8000
```

## 接本地模型（Ollama）

```powershell
ollama serve                       # 另开一个终端常驻
ollama pull deepseek-r1:7b         # 约 4.7G；8G 显存建议就用这个
# 或轻量：ollama pull deepseek-r1:1.5b
```

`models.yaml` 里的 `local/*` 已经按 `deepseek-r1` 配好。没拉模型时页面上的状态点会是红色，`/api/models` 会列出后端实际拥有的模型名。

## 接 AutoDL 上的 vLLM

这台机器的实际情况：vLLM 监听 `127.0.0.1:8000`（**只有隧道能到**）、`--served-model-name qwen3-30b-a3b`、`--max-model-len 8192`、无 `--api-key`。

```powershell
# 隧道（保持这个终端不动）；本地 18000 → 远端 8000，避开 harness 自己占的 8000
.\scripts\tunnel.ps1
# 另开终端验证
curl.exe -s http://127.0.0.1:18000/v1/models
```

`.env` 里：

```
AUTODL_BASE_URL=http://127.0.0.1:18000/v1
AUTODL_API_KEY=EMPTY
AUTODL_MODEL_NAME=qwen3-30b-a3b
```

## 冒烟测试

```powershell
.\scripts\smoke.ps1          # 三层连通性（Ollama / AutoDL / API）
cd backend; ..\.venv\Scripts\python.exe -m pytest -q
```

## 已知约束（实测）

- vLLM 实例 `--max-num-seqs 2`：同时最多 2 路，第 3 路会排队。
- 该实例未开 reasoning parser：`cloud/*` 默认发 `enable_thinking:false`，若打开思考，内容会以 `<think>` 标签进入正文，由后端切分。
- 本机 8G 显存：`deepseek-r1:7b` 用 `num_ctx=8192` 是安全值，再大容易 OOM。
- `stream_options` 只能在流式请求里出现，非流式分支必须剔除（vLLM 会 400）。

## 后续（见 harness方案.md）

M3：工具调用 + ReAct 循环（`agent/loop.py` 已留缝）· M4：`/v1/chat/completions` 对外 + trace + 金标集回归。
