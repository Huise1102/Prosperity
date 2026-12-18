// 一次性校验：shell 审批 + 改动按文件聚合 + 一键全部撤销。不截图。
const { app, BrowserWindow } = require("electron");
const path = require("node:path");

app.disableHardwareAcceleration();
app.commandLine.appendSwitch("disable-gpu");

const wait = (ms) => new Promise((r) => setTimeout(r, ms));
const URL = process.env.SHOT_URL || "http://127.0.0.1:8013/";

const setValue = (sel, value) => `(() => {
  const el = document.querySelector(${JSON.stringify(sel)});
  if (!el) return false;
  Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, 'value').set.call(el, ${JSON.stringify(value)});
  el.dispatchEvent(new Event('input', { bubbles: true }));
  return true;
})()`;

app.whenReady().then(async () => {
  const win = new BrowserWindow({
    width: 1440,
    height: 920,
    show: true,
    webPreferences: { contextIsolation: true, preload: path.join(__dirname, "preload.cjs") },
  });
  const js = (code) => win.webContents.executeJavaScript(code);
  const clickText = (sel, text) => js(`(() => {
    const el = [...document.querySelectorAll(${JSON.stringify(sel)})].find(n => n.textContent.includes(${JSON.stringify(text)}));
    if (!el) return false;
    el.click();
    return true;
  })()`);

  await win.loadURL(URL);
  await wait(3600);
  await js(`(() => {
    const raw = localStorage.getItem('harness.prefs');
    const p = raw ? JSON.parse(raw) : {};
    p.permission = 'workspace';
    localStorage.setItem('harness.prefs', JSON.stringify(p));
    return true;
  })()`);
  await win.webContents.reload();
  await wait(3400);

  const prompt = [
    "按顺序做三件事，每件都要真的调用工具：",
    "1) 用 write_file 新建 note.md，内容两行：alpha 和 beta；",
    "2) 用 edit_file 把 note.md 里的 alpha 改成 ALPHA；",
    "3) 用 run_shell 执行 echo shell-made > made.txt。",
    "做完用一句话总结。",
  ].join("");

  await js(setValue(".composer textarea", prompt));
  await wait(300);
  await js(`document.querySelector('.btn-send')?.click()`);

  // 一路自动「允许」，顺带记录审批类型
  const approvals = [];
  for (let i = 0; i < 150; i++) {
    await wait(1000);
    const info = await js(`(() => {
      const bar = document.querySelector('.approval');
      if (!bar) return null;
      return {
        summary: bar.querySelector('.approval-text')?.innerText.replace(/\\n/g, " "),
        hasCmd: !!bar.querySelector('.approval-cmd'),
      };
    })()`);
    if (info) {
      approvals.push(info);
      if (info.hasCmd) {
        await clickText(".approval-head .btn-ghost", "看 diff");
        await wait(250);
        console.log("[命令块]", await js(`document.querySelector('.approval-cmd')?.textContent.replace(/\\n/g, " ⏎ ")`));
      }
      await clickText(".btn-approve", "允许");
      continue;
    }
    if (!(await js(`!!document.querySelector('.btn-stop')`))) break;
  }
  console.log("[审批次数]", approvals.length, JSON.stringify(approvals.map((a) => a.summary)));

  // 文件树是否被 shell 刷新（切到文件标签看有没有 made.txt）
  await js(`[...document.querySelectorAll('.side-tab')].find(b => b.textContent.includes('文件'))?.click()`);
  await wait(1200);
  console.log("[文件树含 made.txt]", await js(`[...document.querySelectorAll('.tree-name')].some(n => n.textContent === 'made.txt')`));

  // 改动面板
  console.log("[点改动标签]", await clickText(".preview-tab", "改动"));
  await wait(1500);
  if (!(await js(`!!document.querySelector('.preview-tab.active') && document.querySelectorAll('.change').length`))) {
    await js(`document.querySelectorAll('.preview .iconbtn')[0]?.click()`);
  }
  console.log("[聚合行]", await js(`[...document.querySelectorAll('.change-main')].map(e => e.innerText.replace(/\\n/g, " ")).join(" || ")`));
  console.log("[组内时间线]", await js(`(() => {
    document.querySelector('.change-main')?.click();
    return 'opened';
  })()`));
  await wait(700);
  console.log("[时间线条数]", await js(`document.querySelectorAll('.tl-head').length`));
  console.log("[时间线内容]", await js(`[...document.querySelectorAll('.tl-head')].map(e => e.innerText.replace(/\\n/g, " ")).join(" || ")`));
  console.log("[展开第一条 diff]", await js(`(() => { document.querySelector('.tl-head')?.click(); return true; })()`));
  await wait(1200);
  console.log("[diff 行数]", await js(`document.querySelectorAll('.tl-body .diff-line').length`));

  // 全部撤销（两步）
  console.log("[点全部撤销]", await clickText(".changes-bar .btn-ghost", "全部撤销"));
  await wait(300);
  console.log("[确认文本]", await js(`document.querySelector('.changes-bar .btn-ghost.danger')?.textContent`));
  await clickText(".changes-bar .btn-ghost", "确认全部撤销");
  await wait(2500);
  console.log("[撤销后聚合行]", await js(`[...document.querySelectorAll('.change-main')].map(e => e.innerText.replace(/\\n/g, " ")).join(" || ")`));
  console.log("[撤销后提示]", await js(`document.querySelector('.preview-pane .inline-error')?.textContent || '(无)'`));

  app.quit();
});
