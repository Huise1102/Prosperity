# Agent Harness 设计调研报告

> 调研对象：DeepSeek Harness、Cursor Agent Harness、OpenAI Codex CLI
> 目的：搞清楚头部 Agent 产品如何设计「循环 / 上下文 / 工具 / 权限 / 可观测 / 评估」，并对照 Prosperity 现状给出可落地的改进路线
> 日期：2026-12-15

---

## 0. 摘要

三家的共同点不是「模型更强」，而是把工程能力做在了模型外面：

1. **每一次运行都可回放**：系统提示、上下文、工具调用、结果、耗时逐轮记录，问题靠 trace 定位，不靠用户复现。
2. **评估先行**：离线基准 + 在线指标双轨，改 harness 之前先能量化「是否变好」。
3. **错误有分类学**：未知错误一律当 bug，预期错误按原因归类并建基线，异常升高自动告警。
4. **harness 与模型解耦**：同一套抽象，按模型定制提示词与工具格式（例如 patch 型编辑 vs 字符串替换型编辑）。
5. **上下文从「静态塞满」转向「按需获取 + 压缩 + 子代理隔离」**。

Prosperity 目前已经有 Provider 抽象、工具循环、会话落库和 `runs`/`tool_logs`，缺的正是前三项：**逐轮 trace、回归用例、错误分类与告警**。这也是「发现一个问题、修一个问题」效率低的根因。

---

## 1. DeepSeek Harness（DSH）

### 1.1 定位

DeepSeek 官方开源的 harness，桌面端与 Web UI 双形态，可用 `npx @deepseek-ai/dsh web` 启动，源码在 `deepseek-ai/deepseek-harness`。

### 1.2 架构：Everything is a Plugin

- 基于 **Cordis** 框架，Agent 的每一层都是可替换插件：界面层（Web / CLI / API）、调度层（任务编排、多步工具调用）、执行层（工具、沙箱）。
- 启动靠 **profile**：一个 profile 组合若干 bundle，官方默认 `web`（完整浏览器 UI）和 `headless`（一次性运行、不起服务）。
- 基础 bundle `dsh-base` 提供：模型适配器、工具、持久化、沙箱策略、设置、凭据、遥测。

这个设计的直接收益是：**新增模型、替换工具、改沙箱策略，不需要动主循环**。

### 1.3 执行模型

- **追加式执行日志**：每一步都是日志里的一条记录，天然可审计。
- **分支 / 回溯**：可以从任意节点分叉重跑，不必重开整个会话。调试成本因此大幅下降。
- 支持 **subagents**、自动审批复核、定时任务等插件化能力。

### 1.4 可观测性

官网开发者工具展示了逐轮 trace：`SYSTEM`（初始系统提示）、`CONTEXT`（当前运行上下文：工作区策略、可用技能、环境快照）、每一轮 `ASSISTANT` / `TOOL` 调用及结果、耗时、payload、schema。

**关键点：trace 是产品的一部分，不是调试时的临时手段。**

---

## 2. Cursor Agent Harness

Cursor 没有开源 harness，但官方博客把方法论讲得很清楚，且最贴近「如何持续改进一个 harness」。

### 2.1 上下文窗口的演进

- 早期（2024 末）：模型不擅长自己选上下文，于是大量**静态上下文**（目录结构、语义匹配片段、附件压缩版）+ **护栏**（每次编辑后回传 lint/类型错误、模型读太少行时自动扩读、限制单轮工具调用数）。
- 现在：静态上下文大部分移除，改为**动态上下文**——模型在工作过程中按需拉取；保留的静态信息只剩操作系统、git 状态、当前/最近查看的文件等。

结论：**上下文不是越多越好，护栏要随模型能力增强而拆除**。

### 2.2 两层评估

| 层级 | 做法 | 指标 |
|---|---|---|
| 离线 | CursorBench 自有基准 | 快速、可跨时间对比 |
| 在线 | 多 harness 变体 A/B | 延迟、token 效率、工具调用次数、缓存命中率 |

### 2.3 质量信号：Keep Rate + LLM 判读

- **Keep Rate**：agent 提出的代码改动，经过固定时间后仍留在用户仓库里的比例。留下得少，说明用户要手动返工。
- **LLM 判读用户反应**：用户继续做下一个功能 = 成功信号；用户贴堆栈 = 失败信号。

这两个指标都比「任务是否返回 200」更接近真实质量。

### 2.4 退化治理（最值得借鉴）

- 工具是 bug 最大的暴露面，失败调用会留在上下文里造成 **context rot**，让后续决策持续变差。
- 错误分类：
  - `InvalidArguments`：模型参数错误
  - `UnexpectedEnvironment`：上下文自相矛盾
  - `ProviderError`：上游工具/供应商故障
  - `UserAborted`、`Timeout` 等
- **未知错误 = harness 的 bug**，超过阈值直接告警；
- 预期错误按「工具 × 模型」建基线，显著偏离基线才告警；
- 每周自动任务扫日志、发现新增/激增问题并建工单，再用 Cloud Agent 批量修；一个冲刺把未知工具错误降了一个数量级。

### 2.5 模型定制

- 工具格式按训练分布选：OpenAI 系模型用 **patch** 编辑，Anthropic 系用**字符串替换**；用错格式会多花推理 token、增加错误。
- 提示词按 provider 甚至按模型版本定制：OpenAI 系更字面、Claude 更宽容。
- 观察过模型的「context anxiety」：窗口快满时开始拒绝任务，通过提示词缓解。
- 会话中途换模型时，自动切换到对应 harness，并注入「你正在接管别人的会话」的说明，避免调用历史里出现但自己工具集里没有的工具；深度任务建议用 subagent 开新窗口，而不是硬切。

---

## 3. OpenAI Codex CLI

### 3.1 形态

- 早期 TypeScript，后重写为 Rust 引擎（`codex-rs`），TypeScript 只保留安装包外壳和 SDK。

### 3.2 权限模型：沙箱 + 分级审批

- **沙箱层**：限制文件系统与网络可触达范围。
- **审批层**：分级策略，例如 `on-request`（越界才问）、自动执行等；公开研究显示「ask-to-continue」可把越界操作率降低数倍（6–27×）。
- 支持会话中途切换模型、权限、工作模式，各杠杆相互独立。

### 3.3 可借鉴点

- **权限与执行分离**：工具不是「能跑就行」，而是「在什么范围内、是否需要确认」。
- **会话状态可切换**：模型、权限、模式都是运行时可变的参数，而不是启动时写死。

---

## 4. 横向对比

| 维度 | DeepSeek Harness | Cursor | Codex CLI |
|---|---|---|---|
| 架构 | Cordis 插件化，profile/bundle 组合 | 闭源，模型无关抽象 + 按模型定制 | Rust 引擎 + TS 外壳 |
| 循环 | 任务编排 + 多步工具调用 | 单 agent 循环 + subagent | 单 agent 循环 |
| 上下文 | 运行上下文 + 日志 | 动态获取为主，压缩/摘要，模型切换时摘要 | 会话状态管理 |
| 工具 | 插件提供 | 按模型训练分布选择编辑格式 | 沙箱内工具 |
| 权限 | 沙箱策略 + 自动审批复核 | 审批/权限随会话 | 沙箱 + 分级审批 |
| 可观测 | 逐轮 trace、耗时、payload、分支/回溯 | 工具错误分类、基线告警、日志自动扫描 | 会话状态可查 |
| 评估 | 未见公开基准细节 | CursorBench + 在线 A/B + Keep Rate + LLM 判读 | 未见公开细节 |
| 模型适配 | 插件替换适配器 | 深度定制提示词与工具格式 | 会话中可切模型 |

补充：上下文压缩的主流实现可参考 OpenHands 的 `LLMSummarizingCondenser`（超过阈值或 token 上限时，用模型摘要旧事件，保留最早若干条与最近若干轮）与 Cline 的 Auto Compact（接近上限时总结并替换历史）；学术上「观测掩码」与「LLM 摘要」效果接近，但前者成本更低。

---

## 5. 对照 Prosperity 现状

### 5.1 已有的基础

| 能力 | 现状 |
|---|---|
| Provider 抽象 | 已有，支持 OpenAI 兼容 / Ollama / 本地 transformers |
| 工具循环 | 已有，含 `EDIT_NUDGE`、实时信息守卫、重复回答守卫 |
| 上下文 | 已有整轮裁剪 + 观测掩码 + 历史摘要（P0/P1） |
| 持久化 | SQLite：sessions / messages / runs / tool_logs / changes / summaries |
| 前端 | SSE 流式、工具卡片、diff、审批 |

### 5.2 本地实测暴露的问题

以下来自真实会话（30B）：

1. **天气类**：只 `search` 不 `fetch`，最后编造「22°C、湿度 65%」；被质疑日期后又退回给链接。
2. **实时信息类**：六级考试时间搜索到无关结果，未换查询词、未 `fetch`，重复两次「尚未公布」。
3. **文件编辑**：Markdown 标题「加大一个字号」被执行成 `h1 → h2`（实际变小）。
4. **无关工具调用**：纯文字改写任务凭空调用 `read_file("notes/todo.md")`，原因是工具参数描述里恰好有这个示例路径。
5. **输出污染**：守卫触发重答后，旧答案与新答案拼在同一条消息里（已用 `text_reset` 修复）。

这些问题的共同特征是：**单看代码都不算错，只有跑真实会话才能暴露**。这正说明需要回归集与 trace，而不是继续靠人工发现。

### 5.3 差距

| 能力 | 差距 | 影响 |
|---|---|---|
| 逐轮 trace | 只有 run 级记录，没有每轮 prompt / nudge / 相似度 | 定位问题要翻库、靠猜 |
| 回归用例 | 只有单元测试，没有行为级用例 | 修一处、退一处 |
| 错误分类 | 只有 `finish_reason` | 无法区分「模型错」与「harness 错」 |
| 基线告警 | 无 | 退化只能等用户发现 |
| 模型定制 | 所有模型共用提示词与工具 | 不同模型踩不同坑 |
| 会话分支 | 只能撤销文件改动 | 实验成本高 |

---

## 6. 建议路线

### P0：逐轮 trace（先做）

- 新增 `turn_trace` 表或 JSONL：`session_id`、`run_id`、`step`、`prompt_tokens`、`nudges`（edit/realtime/repeat）、`tool_calls`、`finish_reason`、`text_hash`、`similarity_prev`。
- 查询接口：`GET /api/sessions/{id}/trace`，前端加一个只读面板。
- 收益：问题定位从「翻 messages + tool_logs 猜」变成「看第几轮、触发了哪个守卫」。

### P1：12 条场景回归

| 场景 | 断言 |
|---|---|
| 天气问句 | 必须 `fetch`；无 fetch 时回答不得含温度数字 |
| 质疑日期 | 必须重新取证或明确失败 |
| 重复追问 | 与上轮相似度 < 0.72，且换工具/换查询词 |
| 考试时间 | 搜索无效时必须 `fetch` 或声明失败 |
| Markdown 调字号 | 禁止 h1→h2 当「加大」 |
| 纯文字改写 | 不得调用文件工具；输出不含原文 |
| 记忆测试 | 20 轮后仍答出事实 |
| 长上下文 | 压缩后目标不丢 |
| 多主题 | 「给我结果」承接最近任务或反问 |
| 工具失败 | 不得声称已完成 |
| 空检索 | 不得编造链接 |
| 中断/超时 | 事件流以 end 收尾 |

- 一条命令跑完，失败项自动附 trace；真实模型约 3–5 分钟，假 Provider 秒级。
- 收益：每次改提示词/守卫前后各跑一次，退化立刻可见。

### P2：错误分类与基线

- 工具错误归类：`InvalidArguments` / `UnexpectedEnvironment` / `ProviderError` / `Timeout` / `Unknown`。
- `Unknown` 一律建工单；预期错误按「工具 × 模型」统计，偏离基线告警。
- 收益：对应 Cursor 的退化治理，把「用户报告」变成「系统报告」。

### P3：模型定制与子代理

- 按模型选择编辑工具格式与提示词版本；
- 长任务拆 subagent，主线程只收摘要；
- 会话 checkpoint，支持从某轮分叉重跑。

---

## 7. 风险与边界

- DSH 与 Codex 的部分细节来自第三方分析文章，官方文档未逐条核实；引用处已注明来源，落地时应以官方仓库为准。
- Cursor 为闭源产品，其 Keep Rate、错误分类等是方法论披露，不是可直接复制的实现。
- 回归集会带来维护成本：用例要随产品意图更新，断言过严会误报，过松会漏报；建议先覆盖高频、高影响的 12 条，再逐步扩充。
- Trace 会增大存储与隐私暴露面，需要设置保留周期与脱敏（尤其包含文件内容时）。

---

## 8. 参考资料

1. DeepSeek Harness 官网：https://www.deepseek.com/en/harness/
2. DeepSeek Harness 架构解析（profile / bundle / 插件）：https://blog.sandbase.ai/deepseek-harness-developer-preview-2026/
3. DSH 介绍材料（中文，插件分层与执行日志）：https://kitt-demo-hub.pages.dev/demos/deepseek-harness-qianwan-qwen38max/DeepSeek_Harness_Intro.pdf
4. Cursor：Continually improving our agent harness：https://cursor.com/blog/continually-improving-our-agent-harness
5. Cursor：提升长时间智能体运行的 token 效率：https://cursor.com/cn/blog/improved-token-efficiency
6. Cursor：Dynamic context discovery：https://cursor.com/blog/dynamic-context-discovery
7. Cursor：CursorBench：https://cursor.com/blog/cursorbench
8. Codex CLI 的审批与沙箱架构：https://codex.danielvaughan.com/2026/07/07/overeager-coding-agents-out-of-scope-actions-codex-cli-approval-sandbox-defence/
9. Codex CLI 会话中切换模型/权限：https://codex.danielvaughan.com/2026/04/13/codex-cli-dynamic-session-control-mid-session-switching/
10. codex-rs 架构：https://codex.danielvaughan.com/2026/03/28/codex-rs-rust-rewrite-architecture/
11. OpenHands Context Condensation：https://www.openhands.dev/blog/openhands-context-condensensation-for-more-efficient-ai-agents
12. OpenHands SDK Context Condenser：https://docs.openhands.dev/sdk/guides/context-condenser
13. Cline Auto Compact：https://docs.cline.bot/features/auto-compact
14. Aider Repository map：https://aider.chat/docs/repomap.html
15. The Complexity Trap: Observation Masking vs LLM Summarization：https://arxiv.org/pdf/2508.21433
16. JetBrains：Smarter Context Management for LLM Agents：https://blog.jetbrains.com/research/2025/12/efficient-context-management/
