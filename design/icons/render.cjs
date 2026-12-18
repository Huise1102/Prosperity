// 把 design/icons/*.svg 渲染成 1024 PNG（Electron 离屏渲染，避免依赖 cairo/inkscape）
// 用法： env -u ELECTRON_RUN_AS_NODE ./desktop/node_modules/electron/dist/electron.exe design/icons/render.cjs
const { app, BrowserWindow } = require("electron");
const fs = require("node:fs");
const path = require("node:path");

app.disableHardwareAcceleration();
app.commandLine.appendSwitch("disable-gpu");

const DIR = __dirname;
const wait = (ms) => new Promise((r) => setTimeout(r, ms));

app.whenReady().then(async () => {
  // 复用一个离屏窗口：反复 new BrowserWindow({offscreen}) 第二张开始容易 ERR_FAILED
  const win = new BrowserWindow({
    width: 1024,
    height: 1024,
    show: false,
    frame: false,
    transparent: true,
    backgroundColor: "#00000000",
    webPreferences: { offscreen: true, contextIsolation: true, nodeIntegration: false },
  });
  win.setContentSize(1024, 1024);
  await wait(400);

  const files = fs.readdirSync(DIR).filter((f) => f.endsWith(".svg")).sort();
  for (const file of files) {
    const svgPath = path.join(DIR, file);
    const pngPath = path.join(DIR, file.replace(/\.svg$/, ".png"));
    await win.loadFile(svgPath);
    await wait(500);
    win.webContents.invalidate();
    await wait(250);
    const image = await win.webContents.capturePage();
    const size = image.getSize();
    fs.writeFileSync(pngPath, image.toPNG());
    console.log(`[render] ${file} -> ${path.basename(pngPath)} ${size.width}x${size.height}`);
  }

  app.quit();
});
