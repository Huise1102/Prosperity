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
| 工具默认**关闭**、按模型条目开 | R1 系没有工具模板；vLLM 没开 `--tool-call-parser` 时会把调用写成正文，宁可显式开启 |
| 思考内容有 `ThinkSplitter` | 本项目的 vLLM 没开 `--reasoning-parser`，Qwen3 的 `<think>` 会混进正文 |

## 目录

```
backend/            FastAPI + 事件流 + SQLite
  app/core/         配置、事件模型、类型、错误、工作区（workspace.py）
  app/providers/    ollama_native / openai_compat / think_split
  app/agent/        上下文预算、工具注册表（tools.py）、ReAct 循环（loop.py）、@ 引用（mentions.py）
                    自动检查回灌（checks.py）、命令白名单（allowlist.py）、执行轨迹（trace.py）、技能（skills.py）、MCP 接入（mcp.py）
  app/api/          health / models / sessions / chat(SSE) / tools / fs(文件管理) / preferences(偏好) / approvals
  app/cli.py        命令行入口（第四种外壳，连同一个后端）
frontend/           Vite + React + TS（无第三方 UI 库）
  src/components/   会话、输入框、消息（含任务清单卡片与 Trace 弹窗）、设置、文件树（FileTree）、预览（Preview）、顶栏菜单
models.yaml         模型清单（默认模板，加后端 = 加 YAML）
data/models.user.yaml  用户在设置页图形化增删改后的覆盖层（自动生成，被 gitignore；删掉即回到模板默认）
.harness/           仓库自声明配置：checks.json（自动检查命令）、allow.json（命令与 MCP 工具白名单）
scripts/            隧道、冒烟测试、金标集评测（eval.py）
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

## 命令行（CLI）

第四种入口：同一个后端，终端里直接用。它只做客户端，协议（`/api/chat` 的 SSE + `/api/approvals`）与网页端完全一致，不复制任何 Agent 逻辑。

```powershell
cd backend
..\.venv\Scripts\python.exe -m app.cli "看一下 backend/app/main.py 做了什么"
..\.venv\Scripts\python.exe -m app.cli -p "总结这个报错" < err.log      # 非交互，正文只进 stdout
git diff | ..\.venv\Scripts\python.exe -m app.cli -p "审一下这次改动"   # 管道输入
```

| 参数 | 作用 |
| --- | --- |
| `-p, --print` | 非交互：正文进 stdout、工具与审批信息进 stderr；**写盘审批一律拒绝**，权限默认只读 |
| `--permission readonly\|workspace\|full` | 权限档位（交互式默认 `workspace`） |
| `--model` / `--session` / `--skill` | 切模型、续会话（上一轮结束会打印会话 id）、启用技能（可重复） |
| `--url` / `--stats` / `--thinking` | 后端地址（默认 `http://127.0.0.1:8765`，可用 `HARNESS_URL` 覆盖；若按「快速开始」起在 8000 就加 `--url http://127.0.0.1:8000`）、结束打印 finish 与耗时、把思考过程打到 stderr |

- 交互式下写文件会先打印 diff 再问 `允许这次操作？[y/N]`，答 `y` 才落盘；
- 退出码：`0` 正常、`1` 上游/网络错误、`2` 有写盘被拒绝、`130` Ctrl+C。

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

> 这台实例已配好免密（公钥在 `~/.ssh/id_ed25519.pub`，已写进实例的 `authorized_keys`），`tunnel.ps1` 不再问密码。实例关机重开后 IP/端口会变，记得同步改 `.env` 里的 `AUTODL_SSH_HOST/PORT`。
>
> 隧道会自己重连：ssh 断开（实测过半夜 `exit 255`）后 5 秒重试一次，Ctrl+C 才真正退出。
>
> 工具调用在这台 vLLM 上**实测可用**：问「现在几点」会真的走 `now` 工具，`tool_call → tool_result → 正文` 全链路正常。

`.env` 里：

```
AUTODL_BASE_URL=http://127.0.0.1:18000/v1
AUTODL_API_KEY=EMPTY
AUTODL_MODEL_NAME=qwen3-30b-a3b
```

## 工具调用（M3 ReAct）

`backend/app/agent/tools.py` 里注册了十三个自研工具：检索侧 `glob`（按路径模式找文件，支持 `**`）、`grep`（正则搜内容，返回「文件:行号: 内容」，自动跳过 `.git` / `node_modules` / `.venv`）；读侧 `now`（当前时间）、`calc`（纯算术表达式）、`list_dir`、`read_file`（支持 `paths` 一次读多个文件，单文件配额 1800 字，比分多次调用省一轮）；写侧 `write_file`（整份覆盖/新建）、`edit_file`（str_replace，old 必须唯一命中）、`run_shell`（执行命令）；联网侧 `search`（检索）、`fetch`（抓正文）；协作侧 `todo_write`（维护任务清单）、`load_skill`（按需读取已启用技能的完整规范，技能正文不再整份注入）。路径全部锁在工作区内，拒绝 `.env` / `.git` / `.venv` / `node_modules`。加工具就是加一个 `@tool` 装饰的 async 函数，`loop.py` 不认识任何具体工具。

**任务清单**：多步骤任务里模型会调 `todo_write` 维护一份三态清单（待办 / 进行中 / 已完成）。清单落库并跨轮注入（压缩摘要把旧消息压掉了也不丢），界面上是一张「已完成 N/M」的卡片；每轮还会把清单补进 prompt，因为工具结果只保留最近 1 条，`todo_write` 的返回值迟早会被上下文清理抹掉。

除了自研工具，`data/mcp.yaml` 里声明的 MCP server 会在启动时以 stdio 拉起，工具按 `mcp__<server>__<tool>` 注册进同一张表（见 `agent/mcp.py`），调用走同一套超时/截断/异常闸。MCP 工具也算「会动外部状态」：只读档下既不暴露也不执行，工作区内修改档下每次调用都要你点一次同意（参数就是审批预览），完全访问档才直通。

机制：

```
模型返回 tool_calls → 逐个执行（同批只读调用并发，写类串行；12s 超时、4000 字截断、异常翻成文本）
  → SSE 推 tool_call / tool_result 事件（前端渲染成卡片）
  → 结果作为 role=tool 消息回填，连同上一轮 assistant(tool_calls) 一起重发
  → 最多 max_steps 轮（默认 4），用尽时 end.reason=tool_limit
```

开关在 `models.yaml` 的**模型条目**上，默认关闭：

```yaml
      - id: cloud/qwen3-30b-a3b
        tools: true         # 只有开启的模型才会收到工具清单
        max_steps: 4
```

为什么默认关：`deepseek-r1` 系（含本地 R1 蒸馏）没有工具模板；vLLM 启动时若没加
`--enable-auto-tool-choice --tool-call-parser hermes`，模型会把调用写成正文而不是 `tool_calls`。
这两类情况开着只会让回答变差，不如显式打开。

写工具受**权限**约束，两道关：

1. 只读时 `schemas()` 里根本不出现 `write_file` / `edit_file`（模型看不到就不会调）；
2. 万一对旧 schema 硬发调用，`call()` 里再拦一次，回一句「当前权限是只读」。

权限来自设置页（只读 / 工作区内修改 / 完全访问），随 `/api/chat` 的 `permission` 字段带上来。
这是**本地自用工具**的取舍：校验放在后端执行点，但档位由前端声明——别把它当多租户的鉴权。

这一层还有两个「不靠模型自觉」的机制：

- **十一道守卫闸**：改动未落盘、新建产出物未落盘、说「运行」却没执行、窗口被关闭被误诊、实时信息未取证、
  回答与上轮重复、数字缺少正文依据、地点缺少依据、工具调用重复、`run_shell` 命令过长、自动检查未通过。
  多数在整轮结束时兜（各只兜一次，避免死循环），工具去重与命令过长在执行层直接拦；
- **新建产出物必须落盘**：用户说「写一个程序 / 脚本 / 游戏 / 页面」时，只把代码贴在回复里会被打回，
  要求用 `write_file` 建成真实文件；说「运行」时按「先落盘再 `python 文件名`」，
  不许把整段代码塞进 `python -c`（实测超 2000 字符直接被拒，模型还会让用户自己存文件）；
- **追问豁免**：`【澄清铁律】`要求缺地点先问（问天气没给城市 → 禁止 `search`/`fetch`），
  同时实时取证闸与地点取证闸都会先判「这句话是不是在追问」——模型在问「你在哪个城市」时本来就还没查，
  再逼它去检索就会把搜索引擎按 IP 定位的默认城市当成用户所在地（实测踩过「湛江赤坎」）；
- **承接补全 + 真实时间**：上一轮是追问、这一轮只补个短参数（「苏州」）时，后端把两轮拼成完整问题
  （`今天天气怎么样 苏州`）再送模型，否则弱模型会把「苏州」当成新问题、回一段城市介绍；
  同时在输入前注入真实当前时间——模型训练数据里的日期会过期，不注入就会编出几年前的「今天」。
- **并发与去重**：同批连续的只读调用 `gather` 并发（上限 4），写工具 / MCP / 清单串行且按序落盘；
  同一 `name+参数` 的只读调用直接复用上次结果，重复超过 3 次停止执行——实测把一次「读取空转 51 轮」压到 2 轮。

已知边界：工具调用本身仍不落库（刷新后卡片消失，文字还在）；`run_shell` 有逐次审批 + 白名单，
但没有沙箱隔离（命令直接落在宿主 shell）；批量编辑还没做，大范围重构仍要多次 `edit_file` 往返。

**执行轨迹（Trace）**：每条回答都带一份 `trace` 事件（同时落库，刷新可回看），节点按真实代码动作记：
`session`（会话准备：历史条数 / 权限 / 是否压缩）→ `context`（上下文装配：偏好、技能、@引用、入模 token）
→ `intent`（意图判定：实时信息 / 文件改动 / 承接追问 / Markdown 约束）→ `model_call`（每轮一次）
→ `tool_call`（每次工具执行）→ `plan` / `checks` / `guard`（清单、自动检查、守卫）→ `finalize`（收尾：终止原因、总轮数、守卫次数、token）。
所以一次普通问答是 5 步起，带工具与守卫的会更长；弹窗顶部同时给「步链路 / 轮模型调用 / 次工具 / 耗时 / token」。

## 工作区与文件管理

harness 不是聊天框：模型得能看见你的仓库，你也得能看见它在改什么。这一层做的是**读**

- 左侧栏「文件」标签 = 工作区树（懒加载，展开才请求下一层），顶部输入框按文件名搜；
- **切换工作区**：点左上角工作区名打开切换弹窗，输入任意目录绝对路径或点「最近用过」，
  切换后文件树、文件工具、自动检查全部跟着换根（`data/workspace.json` 记住上次选择，重启还在）；
- 点任意文件 → 右侧预览：Markdown 有「预览 / 源码」切换，代码带行号，图片直接显示；
- **预览宽度可拖**：抓住右栏左边缘往左拉（默认 360px，最窄 280，最宽到窗口宽 - 80px），
  `←/→` 也能调，双击分隔条回默认；宽度存 `localStorage["harness.panelWidth"]`，重开窗口还在；
  窗口变窄时宽度会被自动收回可用范围，≤900px 时右栏变成整屏浮层（此时不显示分隔条）；
- 预览右上「引用」→ 把 `@相对路径` 插进输入框，发送时后端会把文件内容注入上下文。

接口（都在 `/api` 下，只读）：

| 端点 | 用途 |
|---|---|
| `GET /fs/info` | 工作区根、名字、最近切换过的目录、黑名单 |
| `POST /fs/workspace` | 切换工作区（`{"path": "D:/code/x"}`），换根后工具与文件树立刻生效 |
| `GET /fs/tree?path=&show_hidden=` | 列一层目录（目录在前，隐藏点文件默认不显示） |
| `GET /fs/file?path=` | 读文本（上限 256KB，二进制只回 kind） |
| `GET /fs/raw?path=` | 原样流出图片 / PDF，给 `<img>` 用 |
| `GET /fs/search?q=` | 按文件名模糊搜（深度 6 层，最多 80 条） |

几个刻意的约束：

- **工作区默认是仓库根**，`HARNESS_WORKSPACE=D://some//repo` 可以指到别处，也可以在界面上随时切换；
- **只换一个「根」**：路径规则、黑名单、越界判断全部还走 `core/workspace`，不存在「旧工作区的路径还能读到」这种半切换状态；
- **一套黑名单两处用**：`core/workspace.py` 同时给 HTTP 接口和 `read_file`/`list_dir` 工具用，
  所以界面上看不到 `.venv`、模型也读不到 `.env`，不会出现「界面能看、模型不能看」的不一致；
- **@ 引用只影响当次请求**：注入的是 system 消息，不写进会话历史，刷新后不会越滚越大；
  单文件 20KB、合计 60KB、最多 5 个，超了截断并在页头 `X-Context-Files` 里说明注入了哪些。

## 改动可见

模型改文件不能是黑箱。每次 `write_file` / `edit_file` 成功，会做三件事：

1. **写盘前快照**：`before` 取自旧文件、`after` 是新内容，一起落 `changes` 表（单侧最多 60KB，超了截断）；
2. **算行级 diff**：`difflib.unified_diff`，顺便数出 `+N −M`；
3. **推一条 `change` 事件**：带 `call_id`，所以能挂回对话里那张工具卡片。

界面上：

- 工具卡片底下多一行 `note.md  新建 +3 −0  看 diff`；
- 点它 → 右侧面板切到「改动」，列出本会话所有改动（`+N −M`、时间、工具名），展开看红绿 diff；
- diff 里还能「打开文件」，跳到文件视图核对最终内容。

接口：

| 端点 | 用途 |
|---|---|
| `GET /changes?session_id=&limit=` | 改动列表（只回摘要，不带正文） |
| `GET /changes/{id}` | 单条改动的完整 diff 与前后字节数 |

为什么存 before/after 而不是存 diff 文本：diff 随时能重算（换上下文行数、换算法都行），
而且将来做「撤销这次改动」时，`before` 就是现成的回滚内容。

## 审批（写盘前确认）

「工作区内修改」档下，模型每次要写文件，流程会停下来等你：

```
工具执行到写盘前 → 发 approval 事件（带 diff 预览）
  → 前端在输入框上方弹一条：模型想新建 appr.md  +1 −0   [看 diff] [允许] [拒绝]
  → POST /api/approvals/{id} {allow:true|false}
  → 允许：落盘并推 change 事件；拒绝：工具返回 ok=false，模型收到「用户没有批准」
```

工程上的三个点：

- **旁路事件**：审批是在工具执行中发出的，而循环正卡在 `await tools.call` 上。所以 `run_turn` 收
  一个 `emit` 回调，直接把事件塞进 SSE 队列，不必等循环下一拍；
- **超时即拒绝**：5 分钟内没人点，按拒绝处理——你离开电脑时它不会替你把文件改了；断连/取消同理
  （`finally` 里 `cancel_run` 把挂起的审批全部收掉）；
- **完全访问不打扰**：档位是 `full` 时闸门直接放行，只留改动记录。
- **白名单免打扰**：`.harness/allow.json` 里声明过的命令直接放行，不再逐次弹审批：

  ```json
  ["python -m pytest", "pnpm exec tsc", "/^pnpm (run )?\\w+$/"]
  ```

  MCP 工具也可以免逐次审批（只认精确名或正则，**不支持前缀**——一条 `mcp__` 会放过整个 server）：

  ```json
  {"commands": ["python -m pytest"], "tools": ["mcp__fs__read_text_file", "/^mcp__fs__read_.*$/"]}
  ```

  普通字符串按「前缀 + 词边界」匹配，`/…/` 包起来按正则 fullmatch；
  带 `&&` `||` `|` `;` `<` `>`、反引号、`$(`、换行的复合命令一律不命中——免审批只覆盖「一条简单命令」。

## 撤销

改动面板里每条记录都有「撤销」（点两次确认）。规则很保守：

- 磁盘上的内容**必须仍是这次改动写下的样子**，否则 409 拒绝——因为可能是下一轮对话又改过，
  盲目回滚会把别人的改动一起冲掉；
- 撤销「新建」= 删掉文件；撤销「修改」= 写回 `before`；
- 撤销本身也记一条改动（`tool=revert`），所以能再撤回来。

`POST /api/changes/{id}/revert`，返回 `{action: "deleted"|"wrote"}`。

## 设置页

入口在侧边栏左下角（原来的 `v0.1 本地·AutoDL·API` 那一行），五栏：**通用设置 / 模型 / 技能 / 偏好 / 插件**。

| 分组 | 内容 | 是否真生效 |
| --- | --- | --- |
| 通用 | 权限、语言、外观、字号、发送方式、显示思考过程 | 外观（深/浅/跟随系统）、字号、发送方式、思考显示**立即生效**并写进 `localStorage`；权限会随请求带给后端（决定暴露哪些工具），语言目前只记录偏好 |
| 模型 | **云端 API / 本地模型 / 服务器模型** 三张接入方式卡片，点进各自子页面可图形化增删改接入点（provider）与模型：填 base_url / api_key / 供应商、测试连接、设默认、自由切换三条线路 | **这是唯一的切模型入口**：顶部只留一个只读胶囊（显示当前模型 + 后端），点它直接跳到这一栏；选择会写进 `localStorage`，下次打开还是它。设备连接地址（手机连 PC）也在这组 |
| 技能 | 勾选本轮要注入的技能（`skills/` 与 `data/skills/` 下的 Markdown），支持查看正文与删除用户技能 | 勾选的技能只下发「名称 + 描述」菜单，正文由模型按需 `load_skill` 拉取；每轮随请求带给后端 |
| 插件 | 内置工具清单（读 `/api/tools`，来自后端注册表）+ 三张扩展位：联网搜索 / MCP 服务 / 文件写入 | 只读；扩展位的启用状态按真实注册表动态判定（例如出现 `mcp__*` 工具才显示 MCP 已启用） |
| 偏好 | 单份 Markdown 个人偏好（`data/harness.md`），与工作区根 `AGENTS.md` 一起按「项目规则 → 个人偏好」注入 | 保存后下一轮生效，单份上限 12000 字符 |

主题是变量驱动的：`:root` 是深色，`:root[data-theme="light"]` 只覆盖变量，组件样式一律走 `var()`；字号只改 `--bubble-fs`，不动界面密度。偏好存在 `harness.prefs`，首帧前由 `initPrefs()` 落到 `<html data-theme data-fs>`，不会闪白。

## 冒烟测试

```powershell
.\scripts\smoke.ps1          # 三层连通性（Ollama / AutoDL / API）
cd backend; ..\.venv\Scripts\python.exe -m pytest -q
```

## 金标集冒烟评测

比冒烟更进一步：6 条固定问题跑真模型，断言「用没用对工具、轮数有没有超标、答案里有没有关键内容」，
并打印轮数 / 入出 token / 首字 / 耗时的表格——改造前后可以直接对比。它不替代人工评估，只负责发现退步。

断言支持 `tools` / `tools_absent`（该调 / 不该调）、`rounds` 上限、`text` / `text_absent` 关键词；
`weather_no_city` 专门锁「缺地点先追问」：期望 1 轮、零工具调用、答案里出现「城市/地区」且不含 `℃`。

```powershell
cd backend
..\.venv\Scripts\python.exe ..\scripts\eval.py              # 6/6 通过算正常
..\.venv\Scripts\python.exe ..\scripts\eval.py --only batch_read --skip weather
```

退出码 `0` 全通过、`1` 有失败、`2` 连不上后端。用例定义在脚本顶部的 `CASES`，加一条就是加个 dict。

## 桌面版（Electron）

```powershell
cd desktop
pnpm install                 # 需要环境变量 ELECTRON_MIRROR=https://npmmirror.com/mirrors/electron/
pnpm start                   # 起窗口，内部自动拉起后端（127.0.0.1:8765）
pnpm dist                    # 打包成 Windows 安装包（产物在 desktop/release）
```

要点：
- 桌面壳**不重写前端**，它只做三件事：拉起 `uvicorn`、等 `/api/health` 通过、用窗口加载本机地址。退出时用 `taskkill /T /F` 收掉整棵进程树。
- 后端解释器按顺序找：`HARNESS_PYTHON` 环境变量 → 项目 `.venv` → PATH 里的 `python`。所以**换机器要先建 venv**；要分发给别人装，得先把 Python 用 PyInstaller 打成 exe（还没做，属于"真发布"那一步）。
- 窗口尺寸会被记住（`%APPDATA%/Prosperity Harness/window-state.json`）。

### 无边框窗口（自绘标题栏）

窗口用 `frame: false`，系统标题栏和菜单栏都不要了。顶栏从左到右是：

```
[侧边栏] [搜索] [筛选] │ 编辑(E)  窗口(W)  帮助(H)  关于(A)   ……   [模型胶囊] [清空] [─ ▢ ✕]
```

- `desktop/preload.cjs` 用 `contextBridge` 暴露窗口动作和菜单动作（编辑/窗口/打开文档），没开 `nodeIntegration`；
- 前端顶栏 `-webkit-app-region: drag` 当拖动区，里面的按钮 / 菜单 / 输入框都标 `no-drag`，双击空白处最大化；
- 右上角三个窗口按钮由 React 画，只在 `window.desktop` 存在时渲染——**浏览器里打开就是普通网页**；
- 菜单是真的可用，不是装饰：编辑走 `webContents` 的原生 undo/redo/cut/copy/paste/selectAll；窗口能最小化/最大化/全屏/开发者工具；帮助直接打开 `README.md` / `harness方案.md`；关于弹版本面板。浏览器里只保留「编辑」和「关于」；
- 快捷键不依赖菜单栏：`main.cjs` 里用 `before-input-event` 接住 `Ctrl+R`、`Ctrl+Shift+I`/`F12`、`F11`；
- 后端起不来时改成弹一个**带边框**的小窗口，否则无边框的报错页连关都关不掉。

macOS 上同理但还多一步（红绿灯按钮位置），本项目只针对 Windows 验证过。

### 侧边栏收起 / 搜索 / 筛选

- 顶栏最左那个「面板」图标是唯一的开关：桌面整条滑出视野（`margin-left: -252px`），手机上切换抽屉。状态存 `localStorage["harness.sidebar"]`。
- 放大镜打开顶栏搜索框，输入即时过滤左侧会话标题，Esc 或再点一次清空并收起。
- 漏斗是会话时间筛选：全部 / 今天 / 近 7 天，生效时图标变蓝。
- 三条都在前端做，会话量大了再谈后端分页。

### 图标与快捷方式

```powershell
.\scripts\create-shortcut.ps1          # 建桌面 + 开始菜单快捷方式（带自定义图标）
.\scripts\create-shortcut.ps1 -Remove  # 删掉
```

- 图标文件：`desktop/build/icon-c2.ico`（7 帧：16/24/32/48/64/128 用 32bpp DIB，256 用 PNG；图形在画布内**撑满 98%**，所以和别的桌面图标摆一起不会显小）、`icon-256.png`（窗口图标）、`frontend/public/favicon.png`。源文件在 `design/icons/`——透明底、黄铜色罗盘指针，外面三道交错的环，指针从环中间穿过；改图标跑 `design/icons/make-ico.py` 就一次性重出所有尺寸。
- 双击快捷方式**不会弹黑框**：快捷方式直接指向 `electron.exe` 并把 `desktop/` 作为参数传进去。实测点开 → 窗口标题 `Prosperity Harness`、后端自动起在 8765、关掉后进程与端口都干净。
- 窗口图标和任务栏图标走 `app.setAppUserModelId("com.prosperity.harness")`，不会显示成 Electron 默认图标。
- 注意：快捷方式里写的是 `node_modules\electron\dist\electron.exe` 的绝对路径，**升级 Electron 或换目录后要重新跑一次脚本**。
- `pnpm dist` 打 NSIS 安装包时会自动创建同名桌面/开始菜单快捷方式（`createDesktopShortcut: true`），图标同样来自 `desktop/build/icon-c2.ico`。

## 手机版（Android APK / Capacitor）

手机是**薄客户端**：同一份前端打进 WebView，连你电脑上的 harness（旧手机连不上 127.0.0.1，所以必须先开局域网服务）。

```powershell
# 1) 电脑上：允许局域网访问（会打印内网地址，例如 http://192.168.0.106:8000）
.\scripts\serve-lan.ps1

# 2) 构建 APK
cd frontend
pnpm build
npx cap sync android
cd android
$env:JAVA_HOME="<JDK21 路径>"; $env:ANDROID_HOME="$env:LOCALAPPDATA\Android\Sdk"
.\gradlew.bat assembleDebug
# 产物：frontend/android/app/build/outputs/apk/debug/app-debug.apk
```

安装后打开 App → 右上角「连接」→ 填 `http://<电脑内网IP>:8000` → 测试连接 → 保存。

注意：
- 明文 HTTP 已在 `AndroidManifest.xml` 开 `usesCleartextTraffic`，`capacitor.config.ts` 里 `cleartext: true` + `allowMixedContent: true`；否则 WebView 会静默拒绝请求。
- 后端 CORS 已放行私网段（`10/8`、`192.168/16`、`172.16/12`）与 `capacitor://localhost`，无需手改。
- Windows 防火墙首次会弹窗，选「允许专用网络」；手机与电脑必须在同一个 WiFi（不要用访客网络，通常隔离）。如果连不上且没弹窗，用**管理员** PowerShell 手动放行：
  ```powershell
  New-NetFirewallRule -DisplayName "Prosperity Harness 8000" -Direction Inbound -Protocol TCP -LocalPort 8000 -Action Allow -Profile Private
  ```
- 手机装的 APK 是 **debug 签名**，够自己用；上架需要正式签名。

## 踩过的构建坑（省你一次排查）

| 现象 | 原因 | 处置 |
| --- | --- | --- |
| `[fatal] Capacitor CLI requires NodeJS >=24` | Capacitor 9 要求 Node 24，本机是 22 | 用 **Capacitor 7** |
| Gradle 卡在 `services.gradle.org` 超时 | 官方分发源国内基本下不动 | `gradle-wrapper.properties` 换成 `repo.huaweicloud.com/gradle/...` |
| Adoptium 下 JDK 只有 ~700 B/s | 官方源被限速 | 换华为云 `repo.huaweicloud.com/openjdk/`（192MB/17s） |
| `.ps1` 脚本报 `Missing closing '}'` | PowerShell 5.1 把无 BOM 的 UTF-8 当 GBK，中文注释会吞掉引号 | 脚本统一存成 **UTF-8 with BOM** |
| `pnpm install` 报 `ERR_PNPM_IGNORED_BUILDS` | pnpm 12 默认不执行依赖的构建脚本 | 在 `pnpm-workspace.yaml` 里 `allowBuilds`（`esbuild` / `electron`） |

## 已知约束（实测）

- vLLM 实例 `--max-num-seqs 2`：同时最多 2 路，第 3 路会排队。
- 该实例未开 reasoning parser：`cloud/*` 默认发 `enable_thinking:false`，若打开思考，内容会以 `<think>` 标签进入正文，由后端切分。
- 本机 8G 显存：`deepseek-r1:7b` 用 `num_ctx=8192` 是安全值，再大容易 OOM。
- `stream_options` 只能在流式请求里出现，非流式分支必须剔除（vLLM 会 400）。
- 界面里没有「保存 / 新建 / 删除」按钮：改文件目前只能由模型通过写工具做（这也符合 harness 的用法），
  人手上的写操作留到需要时再加。
- 审批只覆盖写盘工具（`write_file` / `edit_file` / `run_shell`）；`run_shell` 属于执行型工具，复用同一个闸。
- 自动检查每轮最多跑一次，命令只来自 `.harness/checks.json`；全量 pytest 约 15–20s，所以只放你愿意每轮承担的命令。
- 命令白名单只覆盖「一条简单命令」：带 `&&` `|` `;` 重定向的复合命令仍会弹审批，也不会命中正则项。
- 撤销不支持跨行区间的精细回滚：改的是整份文件，不是某一段。
- 预览不做语法高亮：没引第三方高亮库，代码块只有等宽 + 行号，够读但不炫。

## 上下文管理

按「先便宜后昂贵」分三层，全部在 `backend/app/agent/` 下：

| 层 | 位置 | 规则 |
| --- | --- | --- |
| 工具结果清理 | `context.py` | 只保留最近 1 条工具输出原文，更早的换成占位符；文件类被清或整轮被丢时，追加「动手前先 read_file 重新取证」提示 |
| 滑动窗口 | `context.py` | 超预算时按「整轮」从最老开始丢，system 永不丢，不留半个 tool 对 |
| 历史压缩 | `compact.py` | token 超过可用预算一半、或用户轮数达 12 且历史够大时，保留最近 3 轮，其余压成 400 字结构化摘要；首次压缩把最初请求原文作为锚点 |

工具输出本身也设了上限（`search` 1200 字符、`fetch` 1500 字符、单次工具 4000 字符），天气意图下 `search` 还会代抓首选页正文，省掉一轮请求。

## 自动检查（诊断回灌）

「改完」不等于「改对」。仓库可以在 `.harness/checks.json` 里声明检查命令，写盘成功后自动跑一遍；
不通过就把错误摘要回灌成一条 system 消息，追加一轮纠正（每轮只跑一次、只兜一次，只读权限下不执行）。

```json
[
  { "name": "后端测试", "cmd": "python -m pytest -q -x", "cwd": "backend", "when": ["backend/**/*.py"] },
  { "name": "前端类型", "cmd": "pnpm exec tsc --noEmit", "cwd": "frontend", "when": ["frontend/**/*.ts", "frontend/**/*.tsx"] }
]
```

- `when` 按本轮改过的文件过滤，命不中就不跑；不写 `when` 表示只要写了盘就跑。
- 没有这份文件时读环境变量 `HARNESS_CHECK_CMDS`（`;` 分隔，cwd 固定工作区根）。
- 两边都没有就整段跳过，默认零开销；`cwd` 越界、命令不存在（exit 127/9009）都按跳过处理。
- 失败摘要只留报错行（pytest 的 `FAILED`、tsc 的 `error TS`、Traceback），上限 1200 字符。
- 执行痕迹在 Trace 里是 `checks` 节点，失败还会多一个 `guard`（reason=`checks`），弹窗顶部直接显示回灌的摘要。

实现见 `backend/app/agent/checks.py`，接入点在 `loop.py` 的工具批次之后。

## 后续

已落地：M3（工具 + ReAct）、Trace（`trace` 事件 + 前端弹窗 + 落库回读）、诊断回灌、CLI、任务清单、并行工具调用、批量读取、金标集冒烟。

还欠的大块（详见《Harness能力对比报告.md》第五节）：

- **沙箱执行**：命令仍落在宿主 shell，没有容器或只读挂载；
- **子代理**：探索型任务无法隔离上下文；
- **批量编辑**：只有单点 `edit_file`，大范围重构要多次往返；
- **计划模式开关**：清单可用，但缺「先只读规划、人工确认后再执行」；
- **评测纵深**：6 条冒烟够发现退步，缺基线快照与趋势；
- 顺手活：工具调用落库（刷新会话保留卡片）、`/v1/chat/completions` 对外。
