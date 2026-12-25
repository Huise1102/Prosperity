import { useCallback, useEffect, useRef, useState } from "react";
import { About } from "./components/About";
import { ActivityPanel } from "./components/ActivityPanel";
import type { ActivityView } from "./components/ActivityPanel";
import { ApprovalBar } from "./components/ApprovalBar";
import { Composer } from "./components/Composer";
import { MessageList } from "./components/MessageList";
import { Settings } from "./components/Settings";
import { Sidebar } from "./components/Sidebar";
import type { SideTab } from "./components/Sidebar";
import { TopBar } from "./components/TopBar";
import { fetchChangeGroups, fetchWorkspace, revertAll, revertFile } from "./api/client";
import { useChat } from "./hooks/useChat";
import type { ChangeGroup, SessionFilter, WorkspaceInfo } from "./types";

type SettingsTab = "general" | "models" | "skills" | "prefs" | "plugins";

const SIDEBAR_KEY = "harness.sidebar";
const PANEL_KEY = "harness.panelWidth";
const NARROW = "(max-width: 760px)";
// 活动栏宽度（px）：默认 360，最窄 280；往左拖基本不限宽（可拉到近满窗）
const PANEL_DEFAULT = 360;
const PANEL_MIN = 280;

function panelMax(): number {
  // 上限几乎等于窗口宽，只给主区留一点点空间，实现「往左拖动没有宽度限制」
  return Math.max(PANEL_MIN, Math.round(window.innerWidth - 80));
}

function clampPanel(value: number): number {
  return Math.max(PANEL_MIN, Math.min(panelMax(), Math.round(value)));
}

function initialPanelWidth(): number {
  try {
    const raw = localStorage.getItem(PANEL_KEY);
    const parsed = raw ? Number(raw) : NaN;
    return Number.isFinite(parsed) ? clampPanel(parsed) : PANEL_DEFAULT;
  } catch {
    return PANEL_DEFAULT;
  }
}

function useMediaQuery(query: string): boolean {
  const [match, setMatch] = useState(() => window.matchMedia(query).matches);
  useEffect(() => {
    const mq = window.matchMedia(query);
    const onChange = () => setMatch(mq.matches);
    mq.addEventListener("change", onChange);
    return () => mq.removeEventListener("change", onChange);
  }, [query]);
  return match;
}

function initialCollapsed(): boolean {
  try {
    return localStorage.getItem(SIDEBAR_KEY) === "collapsed";
  } catch {
    return false;
  }
}

export default function App() {
  const chat = useChat();
  const [settingsOpen, setSettingsOpen] = useState(false);
  const [settingsTab, setSettingsTab] = useState<SettingsTab>("general");
  const [aboutOpen, setAboutOpen] = useState(false);
  const [navOpen, setNavOpen] = useState(false);
  const [collapsed, setCollapsed] = useState(initialCollapsed);
  const [query, setQuery] = useState("");
  const [filter, setFilter] = useState<SessionFilter>("all");
  const [sideTab, setSideTab] = useState<SideTab>("sessions");
  const [ws, setWs] = useState<WorkspaceInfo | null>(null);
  const [previewPath, setPreviewPath] = useState<string | null>(null);
  // 右侧活动栏默认收起，用户点顶部工具栏按钮展开
  const [previewOpen, setPreviewOpen] = useState(false);
  const [panelWidth, setPanelWidth] = useState(initialPanelWidth);
  const [panelView, setPanelView] = useState<ActivityView>("menu");
  const [focusChange, setFocusChange] = useState<string | null>(null);
  const [fsRefreshKey, setFsRefreshKey] = useState(0);
  const [groups, setGroups] = useState<ChangeGroup[]>([]);
  const [changesLoading, setChangesLoading] = useState(false);
  const [changesError, setChangesError] = useState("");
  const insertRef = useRef<((text: string) => void) | null>(null);
  const narrow = useMediaQuery(NARROW);
  // <=900 时右栏是整屏浮层，宽度不参与拖拽
  const compact = useMediaQuery("(max-width: 900px)");
  const desktop = typeof window !== "undefined" ? window.desktop : undefined;

  const model = chat.models.find((m) => m.id === chat.modelId);

  useEffect(() => {
    fetchWorkspace()
      .then(setWs)
      .catch(() => setWs(null));
  }, []);

  // 改动列表跟着会话走：切会话、跑完一轮（changesVersion）、shell 跑完（fsVersion）都重拉
  useEffect(() => {
    setChangesLoading(true);
    fetchChangeGroups(chat.sessionId)
      .then((data) => {
        setGroups(data.files);
        setChangesError("");
      })
      .catch((exc) => setChangesError(String(exc instanceof Error ? exc.message : exc)))
      .finally(() => setChangesLoading(false));
  }, [chat.sessionId, chat.changesVersion, chat.fsVersion]);

  // 窗口变小后原来拖出来的宽度可能超出可用范围，跟着收一下
  useEffect(() => {
    const onResize = () => setPanelWidth((w) => clampPanel(w));
    window.addEventListener("resize", onResize);
    return () => window.removeEventListener("resize", onResize);
  }, []);

  // 拖拽时每次 move 都写 localStorage 会卡手，停手 200ms 再落盘
  useEffect(() => {
    const timer = setTimeout(() => {
      try {
        localStorage.setItem(PANEL_KEY, String(panelWidth));
      } catch {
        /* 隐私模式：只影响本次 */
      }
    }, 200);
    return () => clearTimeout(timer);
  }, [panelWidth]);

  const registerInsert = useCallback((fn: ((text: string) => void) | null) => {
    insertRef.current = fn;
  }, []);

  const openSettings = (tab: SettingsTab) => {
    setSettingsTab(tab);
    setSettingsOpen(true);
    setNavOpen(false);
  };

  const openFile = (path: string) => {
    setPreviewPath(path);
    setPanelView("file");
    setPreviewOpen(true);
    if (narrow) setNavOpen(false);
  };

  const openChange = (id: string) => {
    setFocusChange(id);
    setPanelView("changes");
    setPreviewOpen(true);
    if (narrow) setNavOpen(false);
  };

  const quoteFile = (path: string) => {
    insertRef.current?.(`@${path}`);
  };

  const reloadChanges = useCallback(async () => {
    try {
      const data = await fetchChangeGroups(chat.sessionId);
      setGroups(data.files);
      setChangesError("");
    } catch (exc) {
      setChangesError(String(exc instanceof Error ? exc.message : exc));
    }
  }, [chat.sessionId]);

  const describeRevert = (skipped: { path: string; reason?: string }[], done: number) => {
    if (!skipped.length) return "";
    const head = `${done} 个文件已回滚，${skipped.length} 个跳过：`;
    return head + skipped.map((s) => `${s.path}（${s.reason || "冲突"}）`).join("；");
  };

  // 单个文件：整体回退到最早那份内容（后端先校验「磁盘 == 最后一次改完的样子」）
  const onRevertFile = async (path: string) => {
    if (!chat.sessionId) {
      setChangesError("当前会话还没落库，无法撤销");
      return;
    }
    try {
      const res = await revertFile(chat.sessionId, path);
      setFsRefreshKey((v) => v + 1);
      await reloadChanges();
      setChangesError(describeRevert(res.skipped, res.reverted.length));
    } catch (exc) {
      setChangesError(String(exc instanceof Error ? exc.message : exc));
    }
  };

  // 全部：一次把所有文件都退回本轮开始前的状态
  const onRevertAll = async () => {
    if (!chat.sessionId) {
      setChangesError("当前会话还没落库，无法撤销");
      return;
    }
    try {
      const res = await revertAll(chat.sessionId);
      setFsRefreshKey((v) => v + 1);
      await reloadChanges();
      setChangesError(describeRevert(res.skipped, res.reverted.length));
    } catch (exc) {
      setChangesError(String(exc instanceof Error ? exc.message : exc));
    }
  };

  const toggleCollapsed = () => {
    setCollapsed((prev) => {
      const next = !prev;
      try {
        localStorage.setItem(SIDEBAR_KEY, next ? "collapsed" : "open");
      } catch {
        /* 隐私模式：只影响本次 */
      }
      return next;
    });
  };

  // 手机是抽屉，桌面是整条收起
  const onToggleSidebar = () => {
    if (narrow) setNavOpen((v) => !v);
    else toggleCollapsed();
  };

  const togglePanel = () => {
    setPreviewOpen((prev) => !prev);
  };

  return (
    <div className="app">
      {navOpen ? <div className="nav-mask" onClick={() => setNavOpen(false)} /> : null}

      <TopBar
        collapsed={collapsed}
        onToggleSidebar={onToggleSidebar}
        query={query}
        onQuery={setQuery}
        filter={filter}
        onFilter={setFilter}
        onAbout={() => setAboutOpen(true)}
        panelOpen={previewOpen}
        onTogglePanel={togglePanel}
        desktop={desktop}
      />

      <div className={`app-body${previewOpen ? " with-preview" : ""}`}>
        <Sidebar
          sessions={chat.sessions}
          currentId={chat.sessionId}
          query={query}
          filter={filter}
          tab={sideTab}
          onTab={setSideTab}
          rootName={ws?.name}
          activePath={previewPath}
          fsRefreshKey={fsRefreshKey}
          onNew={() => {
            chat.newSession();
            setQuery("");
            setNavOpen(false);
          }}
          onOpen={(id) => {
            void chat.openSession(id);
            setNavOpen(false);
          }}
          onDelete={(id) => void chat.removeSession(id)}
          onOpenFile={openFile}
          onOpenSettings={() => openSettings("general")}
          onWorkspaceSwitched={() => {
            // 换了工作区：根名字、预览、文件树全部跟着刷新；旧预览路径在新根下无意义
            setPreviewPath(null);
            setPreviewOpen(false);
            setFsRefreshKey((k) => k + 1);
            fetchWorkspace()
              .then(setWs)
              .catch(() => setWs(null));
          }}
          className={collapsed && !narrow ? "collapsed" : navOpen ? "open" : ""}
        />

        <main className="main">
          {chat.error ? (
            <div className="banner">
              <span>{chat.error}</span>
              <button className="btn-ghost tiny" onClick={chat.dismissError}>
                知道了
              </button>
            </div>
          ) : null}

          <MessageList
            messages={chat.messages}
            streaming={chat.streaming}
            onOpenChange={openChange}
          />

          {chat.approval ? (
            <ApprovalBar
              approval={chat.approval}
              onDecide={(allow) => void chat.resolveApproval(allow)}
            />
          ) : null}

          <Composer
            streaming={chat.streaming}
            disabled={!chat.modelId}
            model={model}
            models={chat.models}
            messages={chat.messages}
            onSend={(text) => void chat.send(text)}
            onStop={chat.stop}
            onOpenModels={() => openSettings("models")}
            onPickModel={chat.setModelId}
            registerInsert={registerInsert}
          />
        </main>

        {previewOpen ? (
          <ActivityPanel
            view={panelView}
            onView={setPanelView}
            onClose={() => setPreviewOpen(false)}
            width={panelWidth}
            compact={compact}
            minWidth={PANEL_MIN}
            maxWidth={panelMax()}
            onResize={setPanelWidth}
            onResetWidth={() => setPanelWidth(clampPanel(PANEL_DEFAULT))}
            path={previewPath}
            onQuote={quoteFile}
            refreshKey={fsRefreshKey}
            groups={groups}
            changesLoading={changesLoading}
            changesError={changesError}
            focusId={focusChange}
            onOpenFile={openFile}
            onRefreshChanges={() => void reloadChanges()}
            onRevertFile={onRevertFile}
            onRevertAll={onRevertAll}
            messages={chat.messages}
            modelId={chat.modelId}
          />
        ) : null}
      </div>

      <Settings
        open={settingsOpen}
        initialTab={settingsTab}
        onPickModel={chat.setModelId}
        streaming={chat.streaming}
        onClose={() => setSettingsOpen(false)}
        onSaved={() => {
          void chat.reloadModels(true);
          setFsRefreshKey((v) => v + 1);
        }}
      />

      <About open={aboutOpen} onClose={() => setAboutOpen(false)} model={model} isDesktop={Boolean(desktop)} />
    </div>
  );
}
