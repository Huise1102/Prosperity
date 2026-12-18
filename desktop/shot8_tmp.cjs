const { app, BrowserWindow } = require('electron');
const path = require('path');
const fs = require('fs');
app.whenReady().then(async () => {
  const win = new BrowserWindow({ width: 1280, height: 860, show: false });
  await win.loadURL('http://127.0.0.1:8765');
  await new Promise(r => setTimeout(r, 3000));
  try {
    const img = await win.webContents.capturePage();
    fs.writeFileSync(path.join(__dirname, 'shot8_tmp.png'), img.toPNG());
    console.log('SHOT ok');
  } catch (e) { console.log('ERR ' + e.message); }
  app.quit();
});
