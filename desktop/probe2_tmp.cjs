const { app, BrowserWindow } = require('electron');
const path = require('path');
app.whenReady().then(async () => {
  const win = new BrowserWindow({ width: 1440, height: 900, show: false });
  await win.loadURL('http://127.0.0.1:8765');
  await new Promise(r => setTimeout(r, 2500));
  try {
    const info = await win.webContents.executeJavaScript(`(() => {
      const el = document.querySelector('.activity');
      return {
        w: window.innerWidth,
        activityWidth: el ? el.getBoundingClientRect().width : null,
        activityStyleWidth: el ? el.style.width : null,
        mainWidth: document.querySelector('.main') ? document.querySelector('.main').getBoundingClientRect().width : null,
        sidebarVisible: !!document.querySelector('.sidebar') && !document.querySelector('.sidebar').classList.contains('collapsed')
      };
    })()`);
    console.log(JSON.stringify(info));
  } catch (e) { console.log('ERR', e.message); }
  app.quit();
});
