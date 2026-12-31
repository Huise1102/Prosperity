// Prosperity Harness 桌面壳
// 职责：拉起 Python 后端（uvicorn）→ 等探活通过 → 用窗口加载本机地址 → 退出时收掉子进程
// 后端不在窗口里跑，仍然是"一个 HTTP 服务 + 一个 WebView"，这样桌面版和浏览器版行为完全一致。

const { app, BrowserWindow, Menu, shell, dialog, ipcMain, screen } = require("electron");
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
// 复用了外部已在跑的后端（手动 uvicorn / 上一次没退干净）：退出时不由本窗口收掉
let externalBackend = false;
let win = null;
let quitting = false;

// ── 无边框窗口的自绘按钮 ──────────────────────────────────────
ipcMain.on("win:minimize", (event) => {
  BrowserWindow.fromWebContents(event.sender)?.minimize();
});
ipcMain.on("win:toggle-maximize", (event) => {
  const target = BrowserWindow.fromWebContents(event.sender);
  if (!target) return;
  if (target.isMaximized()) target.unmaximize();
  else target.maximize();
});
ipcMain.on("win:close", (event) => {
  BrowserWindow.fromWebContents(event.sender)?.close();
});

// 切换工作区：弹系统原生的「选择文件夹」对话框（与资源管理器一致，支持新建文件夹）
ipcMain.handle("dialog:choose-directory", async (event, defaultPath) => {
  const target = BrowserWindow.fromWebContents(event.sender);
  const options = {
    title: "选择工作区文件夹",
    buttonLabel: "选择文件夹",
    defaultPath: typeof defaultPath === "string" && defaultPath ? defaultPath : undefined,
    properties: ["openDirectory", "createDirectory"],
  };
  const result = target
    ? await dialog.showOpenDialog(target, options)
    : await dialog.showOpenDialog(options);
  if (result.canceled || !result.filePaths.length) return null;
  return result.filePaths[0];
});

// 自绘菜单栏用：编辑类走 webContents 的原生编辑命令
ipcMain.on("app:edit", (event, action) => {
  const wc = event.sender;
  const allowed = ["undo", "redo", "cut", "copy", "paste", "selectAll"];
  if (!allowed.includes(action) || typeof wc[action] !== "function") return;
  wc[action]();
});

ipcMain.on("app:window", (event, action) => {
  const target = BrowserWindow.fromWebContents(event.sender);
  if (!target) return;
  if (action === "minimize") target.minimize();
  else if (action === "maximize") {
    if (target.isMaximized()) target.unmaximize();
    else target.maximize();
  } else if (action === "fullscreen") target.setFullScreen(!target.isFullScreen());
  else if (action === "devtools") target.webContents.toggleDevTools();
  else if (action === "close") target.close();
});

ipcMain.on("app:open-doc", async (_event, which) => {
  const file = which === "plan" ? "harness方案.md" : "README.md";
  await shell.openPath(path.join(ROOT, file));
});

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

function saveState() {
  if (!win) return;
  try {
    const b = win.getBounds();
    fs.writeFileSync(stateFile(), JSON.stringify(b));
  } catch {
    /* 忽略 */
  }
}

// 取主显示器「去掉任务栏/菜单栏后的可用工作区」边界（整数，避免亚像素细缝）
// Windows 在 scaleFactor 1.5 等非整数缩放下，无边框窗口的宽高会按 2px 对齐：
// 奇数尺寸会被向上取整到下一个偶数。这里把宽高向上取整到偶数，让窗口略大于
// 工作区、溢出部分被显示器边界/任务栏裁掉，从而视觉上精确铺满、不留桌面细缝。
function workAreaBounds() {
  const wa = screen.getPrimaryDisplay().workArea;
  const even = (n) => (n % 2 === 0 ? n : n + 1);
  return { x: wa.x, y: wa.y, width: even(wa.width), height: even(wa.height) };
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
  // 启动即铺满主显示器工作区（去掉任务栏/菜单栏），不留桌面背景细缝
  const wa = workAreaBounds();
  win = new BrowserWindow({
    x: wa.x,
    y: wa.y,
    width: wa.width,
    height: wa.height,
    minWidth: 880,
    minHeight: 600,
    backgroundColor: "#0b0d12",
    title: "Prosperity Harness",
    icon: fs.existsSync(ICON) ? ICON : undefined,
    show: false,
    // 去掉系统标题栏与菜单栏：标题、菜单、最小化/关闭都由前端顶栏自己画
    frame: false,
    autoHideMenuBar: true,
    webPreferences: {
      preload: path.join(__dirname, "preload.cjs"),
      contextIsolation: true,
      nodeIntegration: false,
      spellcheck: false,
    },
  });

  win.setMenuBarVisibility(false);

  // 无边框窗口没有菜单栏，快捷键不能只靠 Menu 的 accelerator，这里兜一层
  win.webContents.on("before-input-event", (event, input) => {
    if (input.type !== "keyDown") return;
    const key = (input.key || "").toLowerCase();
    const mod = input.control || input.meta;
    if (input.key === "F12" || (mod && input.shift && key === "i")) {
      win.webContents.toggleDevTools();
      event.preventDefault();
    } else if (mod && !input.shift && key === "r") {
      win.webContents.reload();
      event.preventDefault();
    } else if (input.key === "F11") {
      win.setFullScreen(!win.isFullScreen());
      event.preventDefault();
    }
  });

  // 无边框窗口在 Windows 上做「铺满」需要精确对齐整数 DIP，且要避开亚像素取整
  // 用 setBounds 对齐一次（workAreaBounds 已向上取整到偶数，规避 2px 对齐误差）
  win.setBounds(wa);

  // 显示前再对齐一次，确保四边都贴住工作区边缘、无细缝
  win.once("ready-to-show", () => {
    win.setBounds(wa);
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
    // 无边框窗口里没有系统标题栏，出错页连关都关不掉；换成带边框的独立窗口
    const detail = resolvePython();
    win.destroy();
    win = new BrowserWindow({
      width: 760,
      height: 460,
      title: "Prosperity Harness · 后端没起来",
      icon: fs.existsSync(ICON) ? ICON : undefined,
      backgroundColor: "#0b0d12",
      webPreferences: { contextIsolation: true, nodeIntegration: false },
    });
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
    // 端口上已经有健康的后端（手动起的 uvicorn、或上次异常退出残留）就直接复用：
    // 否则再 spawn 一个只会抢同一个端口、然后弹「后端已退出」。
    if (await healthCheck()) {
      externalBackend = true;
      console.log(`[backend] 复用已在 ${PORT} 运行的后端（退出窗口不会停它）`);
    } else {
      startBackend();
    }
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
