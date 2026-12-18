# 图标

**Prosperity Harness 的应用图标**：透明底、黄铜色的一枚罗盘指针，外面绕着三道交错的环。

- 指针用四个棱面 + 中脊高光做金属折面，中心是一枚带接触阴影的轴帽，所以不像贴上去的球；
- 环分「远侧整圈（青铜）」和「近侧受光弧（金色，两端收口）」，指针**从环中间穿过**，不是浮在画面上；
- 没有底板：桌面上直接是图形本身，深浅背景下都成立。

## 文件

```
concept-c.svg            图标源文件（1024 画布，透明底，三环）
concept-c-1024.png       母版
concept-c-{512..16}.png  各尺寸（256 同时用作窗口图标、favicon、界面里的品牌标记）
concept-c.ico            7 帧：16/24/32/48/64/128/256，全部来自同一份三环图
render.cjs               把 SVG 渲成 1024 PNG（Electron 离屏，3x DPI 输出 1539px）
make-ico.py              缩尺寸 + 拼 ico（<=128 写 DIB 帧，256 写 PNG），并直接装进 desktop/build
```

尺寸统一：**所有尺寸都用三环完整版**，之前做过一版"小尺寸只留一环"的简化版，因为图标要在桌面、
任务栏、侧边栏保持一致，已弃用。

## 重新渲染

```bash
env -u ELECTRON_RUN_AS_NODE ./desktop/node_modules/electron/dist/electron.exe design/icons/render.cjs
```

目录下所有 `.svg` 都会渲成同名 `.png`；然后跑一次导脚本，所有尺寸和 ico 一起出来：

```bash
./.venv/Scripts/python.exe design/icons/make-ico.py
```

`.ico` 里 **16–128 用传统 32bpp DIB 帧**（含 AND 掩码），只有 256 用 PNG 压缩：Windows shell 对
"整包 PNG 帧"的 ico 解析不稳，快捷方式图标会退回宿主 exe 的图标。

## 已装到哪

| 位置 | 用途 |
|---|---|
| `desktop/build/icon-c2.ico` | 安装包 / 快捷方式（7 帧，图形撑满 98% 画布） |
| `desktop/build/icon-{128,256,512}.png` | 窗口图标、任务栏、打包资源 |
| `frontend/public/favicon.png` | 浏览器标签页 |

改完图标要重跑 `.\scripts\create-shortcut.ps1`。

**图标改了但桌面没变**：Explorer 按「路径」缓存 .lnk 的图标，覆盖同名文件不生效。换文件名
（`icon.ico` → `icon-c.ico` → `icon-c2.ico`）比清缓存可靠；同时改 `create-shortcut.ps1` 和
`desktop/package.json` 里的路径。
