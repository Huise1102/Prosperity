// 预加载：只暴露窗口与菜单动作给渲染进程，不开 nodeIntegration。
const { contextBridge, ipcRenderer } = require("electron");

contextBridge.exposeInMainWorld("desktop", {
  isElectron: true,
  minimize: () => ipcRenderer.send("win:minimize"),
  toggleMaximize: () => ipcRenderer.send("win:toggle-maximize"),
  close: () => ipcRenderer.send("win:close"),
  edit: (action) => ipcRenderer.send("app:edit", action),
  windowAction: (action) => ipcRenderer.send("app:window", action),
  openDoc: (which) => ipcRenderer.send("app:open-doc", which),
  /** 弹系统原生「选择文件夹」框；取消返回 null */
  chooseDirectory: (defaultPath) => ipcRenderer.invoke("dialog:choose-directory", defaultPath),
});
