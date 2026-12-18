import type { ChangeGroup, Message } from "../types";
import { BrowserView } from "./BrowserView";
import { Changes } from "./Changes";
import { DeployView } from "./DeployView";
import { PanelResizer } from "./PanelResizer";
import { Preview } from "./Preview";
import { SideChat } from "./SideChat";
import { TaskSummary } from "./TaskSummary";
import { TerminalView } from "./TerminalView";

export type ActivityView = "menu" | "file" | "changes" | "task" | "browser" | "chat" | "terminal" | "deploy";

const noop = () => {};

interface Props {
  view: ActivityView;
  onView: (v: ActivityView) => void;
  onClose: () => void;
  // 宽度与拖拽调宽
  width: number;
  compact: boolean;
  minWidth: number;
  maxWidth: number;
  onResize: (w: number) => void;
  onResetWidth: () => void;
  // 文件预览
  path: string | null;
  onQuote: (path: string) => void;
  refreshKey: number;
  // 代码变更
  groups: ChangeGroup[];
  changesLoading: boolean;
  changesError: string;
  focusId: string | null;
  onOpenFile: (path: string) => void;
  onRefreshChanges: () => void;
  onRevertFile: (path: string) => Promise<void>;
  onRevertAll: () => Promise<void>;
  // 任务摘要 / 侧边对话
  messages: Message[];
  modelId: string;
}

// 功能入口定义：key 对应视图/动作，icon 为 SVG，label 为名称，desc 为说明
interface Entry {
  key: ActivityView | string;
  label: string;
  desc: string;
  icon: React.ReactNode;
}

const stroke = { fill: "none", stroke: "currentColor", strokeWidth: 1.4, strokeLinecap: "round", strokeLinejoin: "round" } as const;

const ICON_TASK = (
  <svg viewBox="0 0 16 16" width="17" height="17" aria-hidden="true">
    <path d="M4.5 3.5h9M4.5 8h9M4.5 12.5h9" {...stroke} />
    <path d="M2 3.5l.7.7 1-1.2M2 8l.7.7 1-1.2M2 12.5l.7.7 1-1.2" {...stroke} />
  </svg>
);
const ICON_FILE = (
  <svg viewBox="0 0 16 16" width="17" height="17" aria-hidden="true">
    <path d="M4 2.5h4.6l3.4 3.4v7.6H4V2.5Z" {...stroke} />
    <path d="M8.6 2.7v3.2h3.2" {...stroke} />
  </svg>
);
const ICON_GLOBE = (
  <svg viewBox="0 0 16 16" width="17" height="17" aria-hidden="true">
    <circle cx="8" cy="8" r="5.6" {...stroke} />
    <path d="M2.6 8h10.8M8 2.4c1.5 1.6 2.3 3.4 2.3 5.6S9.5 12 8 13.6C6.5 12 5.7 10.2 5.7 8S6.5 4 8 2.4Z" {...stroke} />
  </svg>
);
const ICON_CHAT = (
  <svg viewBox="0 0 16 16" width="17" height="17" aria-hidden="true">
    <path d="M2.5 3.5h11v7h-6.5L4 12.8v-2.3H2.5v-7Z" {...stroke} />
    <path d="M5 6.2h.01M8 6.2h.01M11 6.2h.01" {...stroke} strokeWidth={2.2} />
  </svg>
);
const ICON_CHANGE = (
  <svg viewBox="0 0 16 16" width="17" height="17" aria-hidden="true">
    <rect x="2.5" y="2.5" width="11" height="11" rx="2.2" {...stroke} />
    <path d="M6 8.5h4M6 8.5v-1M6 8.5h4" {...stroke} />
    <path d="M6 8.5h4" {...stroke} />
    <path d="M7.5 5.5h1M7.5 11.5h1" {...stroke} />
  </svg>
);
const ICON_TERMINAL = (
  <svg viewBox="0 0 16 16" width="17" height="17" aria-hidden="true">
    <rect x="2.2" y="2.8" width="11.6" height="10.4" rx="2" {...stroke} />
    <path d="M5 6.2l2.4 2-2.4 2M9 10.4h2.6" {...stroke} />
  </svg>
);
const ICON_DEPLOY = (
  <svg viewBox="0 0 16 16" width="17" height="17" aria-hidden="true">
    <path d="M8 12.8c3.2-1.6 4.8-3.8 4.8-6.3 0-1.1-1.3-1.9-2.4-1.4C9.6 5.6 8.9 6.2 8 6.2S6.4 5.6 5.6 5.1c-1.1-.5-2.4.3-2.4 1.4 0 2.5 1.6 4.7 4.8 6.3Z" {...stroke} />
    <path d="M8 12.8V7.2" {...stroke} />
  </svg>
);
const ICON_CLOSE = (
  <svg viewBox="0 0 16 16" width="16" height="16" aria-hidden="true">
    <path d="M11 3v3h3M5 13v-3H2" {...stroke} />
  </svg>
);
const ICON_BACK = (
  <svg viewBox="0 0 16 16" width="16" height="16" aria-hidden="true">
    <path d="M10 3L5.5 8l4.5 5" {...stroke} />
  </svg>
);

export function ActivityPanel({
  view,
  onView,
  onClose,
  width,
  compact,
  minWidth,
  maxWidth,
  onResize,
  onResetWidth,
  path,
  onQuote,
  refreshKey,
  groups,
  changesLoading,
  changesError,
  focusId,
  onOpenFile,
  onRefreshChanges,
  onRevertFile,
  onRevertAll,
  messages,
  modelId,
}: Props) {
  const entries: Entry[] = [
    { key: "task", label: "任务摘要", desc: "查看任务执行进展、产物汇总及关联信息", icon: ICON_TASK },
    { key: "file", label: "文件", desc: "浏览和预览任务文件", icon: ICON_FILE },
    { key: "browser", label: "浏览器", desc: "浏览及调试网页", icon: ICON_GLOBE },
    { key: "chat", label: "侧边对话", desc: "基于当前上下文开启独立对话，不打断当前任务", icon: ICON_CHAT },
    { key: "changes", label: "代码变更", desc: "查看待提交、已提交和 AI 变更", icon: ICON_CHANGE },
    { key: "terminal", label: "终端", desc: "运行命令及脚本", icon: ICON_TERMINAL },
    { key: "deploy", label: "部署站点", desc: "发布当前网页，获取可分享的站点链接", icon: ICON_DEPLOY },
  ];

  const onEntry = (key: string) => {
    onView(key as ActivityView);
  };

  // ── 展开态 ──
  return (
    <aside
      className="activity"
      aria-label="活动栏"
      style={compact ? undefined : { width, flexBasis: width }}
    >
      {compact ? null : (
        <PanelResizer
          width={width}
          min={minWidth}
          max={maxWidth}
          onChange={onResize}
          onCommit={noop}
          onReset={onResetWidth}
        />
      )}
      <div className="activity-head">
        <div className="activity-head-left">
          {view !== "menu" ? (
            <button className="activity-iconbtn" title="返回功能菜单" aria-label="返回功能菜单" onClick={() => onView("menu")}>
              {ICON_BACK}
            </button>
          ) : null}
          <span className="activity-title">Prosperity</span>
        </div>
        <button className="activity-iconbtn" title="收起栏目" aria-label="收起栏目" onClick={onClose}>
          {ICON_CLOSE}
        </button>
      </div>

      {view === "menu" ? (
        <div className="activity-menu">
          <div className="activity-menu-hint">从这里开始</div>
          <div className="activity-menu-list">
            {entries.map((e) => (
              <button
                key={e.key}
                className={`activity-entry${view === e.key ? " active" : ""}`}
                onClick={() => onEntry(e.key)}
              >
                <span className="activity-entry-icon">{e.icon}</span>
                <span className="activity-entry-text">
                  <span className="activity-entry-label">{e.label}</span>
                  <span className="activity-entry-desc">{e.desc}</span>
                </span>
                {e.key === "terminal" ? <span className="activity-entry-caret">⌄</span> : null}
              </button>
            ))}
          </div>
        </div>
      ) : view === "changes" ? (
        <div className="activity-pane">
          <Changes
            groups={groups}
            loading={changesLoading}
            error={changesError}
            focusId={focusId}
            onOpenFile={onOpenFile}
            onRefresh={onRefreshChanges}
            onRevertFile={onRevertFile}
            onRevertAll={onRevertAll}
          />
        </div>
      ) : view === "task" ? (
        <div className="activity-pane">
          <TaskSummary messages={messages} groups={groups} />
        </div>
      ) : view === "browser" ? (
        <div className="activity-pane">
          <BrowserView />
        </div>
      ) : view === "chat" ? (
        <div className="activity-pane">
          <SideChat modelId={modelId} />
        </div>
      ) : view === "terminal" ? (
        <div className="activity-pane">
          <TerminalView />
        </div>
      ) : view === "deploy" ? (
        <div className="activity-pane">
          <DeployView />
        </div>
      ) : (
        <div className="activity-pane">
          <Preview path={path} onClose={() => onView("menu")} onQuote={onQuote} refreshKey={refreshKey} />
        </div>
      )}
    </aside>
  );
}
