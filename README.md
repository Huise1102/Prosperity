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

### 图标与快捷方式

```powershell
.\scripts\create-shortcut.ps1          # 建桌面 + 开始菜单快捷方式（带自定义图标）
.\scripts\create-shortcut.ps1 -Remove  # 删掉
```

- 图标文件：`desktop/build/icon.ico`（内含 **16/24/32/40/48/64/96/128/256** 九个尺寸，Explorer、任务栏、Alt-Tab 各取所需）、`icon-256.png`（窗口图标）。
- 双击快捷方式**不会弹黑框**：快捷方式直接指向 `electron.exe` 并把 `desktop/` 作为参数传进去。实测点开 → 窗口标题 `Prosperity Harness`、后端自动起在 8765、关掉后进程与端口都干净。
- 窗口图标和任务栏图标走 `app.setAppUserModelId("com.prosperity.harness")`，不会显示成 Electron 默认图标。
- 注意：快捷方式里写的是 `node_modules\electron\dist\electron.exe` 的绝对路径，**升级 Electron 或换目录后要重新跑一次脚本**。
- `pnpm dist` 打 NSIS 安装包时会自动创建同名桌面/开始菜单快捷方式（`createDesktopShortcut: true`），图标同样来自 `desktop/build/icon.ico`。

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

## 后续（见 harness方案.md）

M3：工具调用 + ReAct 循环（`agent/loop.py` 已留缝）· M4：`/v1/chat/completions` 对外 + trace + 金标集回归。
