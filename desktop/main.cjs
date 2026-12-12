// Prosperity Harness 桌面壳
// 职责：拉起 Python 后端（uvicorn）→ 等探活通过 → 用窗口加载本机地址 → 退出时收掉子进程
// 后端不在窗口里跑，仍然是"一个 HTTP 服务 + 一个 WebView"，这样桌面版和浏览器版行为完全一致。

const { app, BrowserWindow, Menu, shell, dialog } = require("electron");
const { spawn, execFile } = require("node:child_process");
const path = require("node:path");
const fs = require("node:fs");
const http = require("node:http");

const ROOT = path.resolve(__dirname, "..");
const PORT = Number(process.env.HARNESS_PORT || 8765);
const URL = `http://127.0.0.1:${PORT}/`;
const SMOKE = process.argv.includes("--smoke");
const SMOKE_OUT = process.env.HARNESS_SMOKE_OUT || path.join(ROOT, ".screenshots", "desktop-smoke.png");
const ICON = path.join(__dirname, "build", "icon-256.png");

let backend = null;
let win = null;
let quitting = false;

// ── 找 Python：优先项目 venv，其次环境变量，最后 PATH ──────────────
function resolvePython() {
  const candidates = [
    process.env.HARNESS_PYTHON,
    path.join(ROOT, ".venv", "Scripts", "python.exe"),
    path.join(ROOT, ".venv", "bin", "python"),
  ].filter(Boolean);
  for (const p of candidates) {
    if (fs.existsSync(p)) return p;
  }
  return process.platform === "win32" ? "python.exe" : "python3";
}

function startBackend() {
  const python = resolvePython();
  const cwd = path.join(ROOT, "backend");
  const args = ["-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", String(PORT), "--log-level", "warning"];

  backend = spawn(python, args, {
    cwd,
    env: { ...process.env, PYTHONIOENCODING: "utf-8", HARNESS_PORT: String(PORT) },
    windowsHide: true,
  });

  backend.on("error", (err) => {
    dialog.showErrorBox("后端启动失败", `无法执行：${python}\n${err.message}`);
  });
  backend.on("exit", (code) => {
    backend = null;
    if (!quitting && code !== 0) {
      dialog.showErrorBox("后端已退出", `uvicorn 退出码 ${code}，请检查 .venv 与 models.yaml。`);
    }
  });
  if (backend.stdout) backend.stdout.on("data", (d) => process.stdout.write(`[backend] ${d}`));
  if (backend.stderr) backend.stderr.on("data", (d) => process.stderr.write(`[backend] ${d}`));
}

function healthCheck() {
  return new Promise((resolve) => {
    const req = http.get(`http://127.0.0.1:${PORT}/api/health`, (res) => {
      res.resume();
      resolve(res.statusCode === 200);
    });
    req.on("error", () => resolve(false));
    req.setTimeout(1200, () => {
      req.destroy();
      resolve(false);
    });
  });
}

async function waitForBackend(timeoutMs = 45000) {
  const started = Date.now();
  while (Date.now() - started < timeoutMs) {
    if (await healthCheck()) return true;
    await new Promise((r) => setTimeout(r, 400));
  }
  return false;
}

function stopBackend() {
  if (!backend) return;
  const pid = backend.pid;
  backend = null;
  try {
    if (process.platform === "win32") {
      // uvicorn 会再起子进程，必须整棵树杀掉
      execFile("taskkill", ["/pid", String(pid), "/T", "/F"], () => {});
    } else {
      killTree(pid);
    }
  } catch {
    /* 尽力而为 */
  }
}

function killTree(pid) {
  try {
    process.kill(-pid, "SIGTERM");
  } catch {
    try {
      process.kill(pid, "SIGTERM");
    } catch {
      /* 忽略 */
    }
  }
}

// ── 窗口状态记忆 ────────────────────────────────────────────────
function stateFile() {
  return path.join(app.getPath("userData"), "window-state.json");
}

function loadState() {
  try {
    return JSON.parse(fs.readFileSync(stateFile(), "utf8"));
  } catch {
    return { width: 1240, height: 840 };
  }
}

function saveState() {
  if (!win) return;
  try {
    const b = win.getBounds();
    fs.writeFileSync(stateFile(), JSON.stringify(b));
  } catch {
    /* 忽略 */
  }
}

function buildMenu() {
  const template = [
    {
      label: "会话",
      submenu: [{ role: "reload", label: "重新加载" }, { role: "forceReload" }, { type: "separator" }, { role: "quit", label: "退出" }],
    },
    { label: "编辑", submenu: [{ role: "undo" }, { role: "redo" }, { type: "separator" }, { role: "cut" }, { role: "copy" }, { role: "paste" }, { role: "selectAll" }] },
    {
      label: "视图",
      submenu: [
        { role: "resetZoom" },
        { role: "zoomIn" },
        { role: "zoomOut" },
        { type: "separator" },
        { role: "toggleDevTools", label: "开发者工具" },
        { role: "togglefullscreen" },
      ],
    },
    {
      label: "帮助",
      submenu: [
        {
          label: "打开文档",
          click: async () => {
            await shell.openPath(path.join(ROOT, "README.md"));
          },
        },
        {
          label: "查看方案",
          click: async () => {
            await shell.openPath(path.join(ROOT, "harness方案.md"));
          },
        },
      ],
    },
  ];
  Menu.setApplicationMenu(Menu.buildFromTemplate(template));
}

async function captureSmoke() {
  try {
    await new Promise((r) => setTimeout(r, 4000));
    const image = await win.webContents.capturePage();
    fs.mkdirSync(path.dirname(SMOKE_OUT), { recursive: true });
    fs.writeFileSync(SMOKE_OUT, image.toPNG());
    console.log(`[smoke] screenshot -> ${SMOKE_OUT}`);
  } catch (err) {
    console.error("[smoke] capture failed:", err);
  } finally {
    quitting = true;
    stopBackend();
    app.quit();
  }
}

async function createWindow() {
  const state = loadState();
  win = new BrowserWindow({
    width: state.width || 1240,
    height: state.height || 840,
    x: state.x,
    y: state.y,
    minWidth: 880,
    minHeight: 600,
    backgroundColor: "#0b0d12",
    title: "Prosperity Harness",
    icon: fs.existsSync(ICON) ? ICON : undefined,
    show: false,
    autoHideMenuBar: false,
    webPreferences: {
      contextIsolation: true,
      nodeIntegration: false,
      spellcheck: false,
    },
  });

  win.once("ready-to-show", () => {
    if (!SMOKE) win.show();
    else win.showInactive();
  });

  win.on("close", saveState);
  win.webContents.setWindowOpenHandler(({ url }) => {
    shell.openExternal(url);
    return { action: "deny" };
  });

  const ok = await waitForBackend();
  if (!ok) {
    const detail = resolvePython();
    await win.loadURL(
      `data:text/html;charset=utf-8,${encodeURIComponent(
        `<body style="font-family:system-ui;background:#0b0d12;color:#e6e9f0;padding:40px;line-height:1.8">
          <h2>后端没起来</h2>
          <p>尝试执行的 Python：<code>${detail}</code></p>
          <p>检查：<br>1) 是否执行过 <code>python -m venv .venv</code> 与 <code>pip install -r backend/requirements.txt</code><br>
          2) 端口 ${PORT} 是否被占用<br>
          3) 命令行手动跑一次 <code>uvicorn app.main:app --port ${PORT}</code> 看报错</p>
          <p>或者用环境变量 HARNESS_PYTHON 指定解释器路径。</p>
        </body>`,
      )}`,
    );
    win.show();
    return;
  }

  await win.loadURL(URL);
  if (SMOKE) void captureSmoke();
}

if (!app.requestSingleInstanceLock()) {
  app.quit();
} else {
  app.on("second-instance", () => {
    if (win) {
      if (win.isMinimized()) win.restore();
      win.focus();
    }
  });

  app.whenReady().then(async () => {
    // 让任务栏把窗口归到这个 AppID 下，图标才不会显示成 electron 默认图标
    app.setAppUserModelId("com.prosperity.harness");
    buildMenu();
    startBackend();
    await createWindow();

    app.on("activate", () => {
      if (BrowserWindow.getAllWindows().length === 0) void createWindow();
    });
  });

  app.on("window-all-closed", () => {
    quitting = true;
    stopBackend();
    app.quit();
  });

  app.on("before-quit", () => {
    quitting = true;
    stopBackend();
  });
}
