import type { Session, SessionFilter } from "../types";
import { FileTree } from "./FileTree";

export type SideTab = "sessions" | "files";

interface Props {
  sessions: Session[];
  currentId: string | null;
  query: string;
  filter: SessionFilter;
  tab: SideTab;
  onTab: (tab: SideTab) => void;
  rootName?: string;
  activePath: string | null;
  fsRefreshKey: number;
  onNew: () => void;
  onOpen: (id: string) => void;
  onDelete: (id: string) => void;
  onOpenFile: (path: string) => void;
  onOpenSettings: () => void;
  onWorkspaceSwitched?: () => void;
  className?: string;
}

function when(ts: number): string {
  const d = new Date(ts * 1000);
  const diff = (Date.now() - d.getTime()) / 1000;
  if (diff < 60) return "刚刚";
  if (diff < 3600) return `${Math.floor(diff / 60)} 分钟前`;
  if (diff < 86400) return `${Math.floor(diff / 3600)} 小时前`;
  return `${d.getMonth() + 1}/${d.getDate()}`;
}

export function Sidebar({
  sessions,
  currentId,
  query,
  filter,
  tab,
  onTab,
  rootName,
  activePath,
  fsRefreshKey,
  onNew,
  onOpen,
  onDelete,
  onOpenFile,
  onOpenSettings,
  onWorkspaceSwitched,
  className,
}: Props) {
  const now = Date.now() / 1000;
  const needle = query.trim().toLowerCase();
  const visible = sessions.filter((s) => {
    if (needle && !(s.title || "").toLowerCase().includes(needle)) return false;
    const age = now - s.updated_at;
    if (filter === "today") return age < 86400;
    if (filter === "week") return age < 7 * 86400;
    return true;
  });

  return (
    <aside className={`sidebar${className ? ` ${className}` : ""}`}>
      <div className="brand">
        <img className="brand-mark" src="/brand.png" alt="" />
        <div className="brand-text">
          <div className="brand-name">Prosperity</div>
          <div className="brand-sub">Agent Harness</div>
        </div>
      </div>

      <div className="side-tabs" role="tablist">
        <button
          className={`side-tab${tab === "sessions" ? " active" : ""}`}
          role="tab"
          aria-selected={tab === "sessions"}
          onClick={() => onTab("sessions")}
        >
          会话
          {sessions.length ? <span className="side-count">{sessions.length}</span> : null}
        </button>
        <button
          className={`side-tab${tab === "files" ? " active" : ""}`}
          role="tab"
          aria-selected={tab === "files"}
          onClick={() => onTab("files")}
        >
          文件
        </button>
      </div>

      {tab === "sessions" ? (
        <>
          <button className="btn-new" onClick={onNew} title="新建会话">
            <span className="plus">+</span>
            <span className="btn-name">新建会话</span>
          </button>

          <div className="session-list">
            {visible.length === 0 ? (
              <div className="session-empty">{sessions.length === 0 ? "还没有会话" : "没有匹配的会话"}</div>
            ) : (
              visible.map((s) => (
                <div
                  key={s.id}
                  className={`session${s.id === currentId ? " active" : ""}`}
                  onClick={() => onOpen(s.id)}
                  role="button"
                  tabIndex={0}
                  title={s.title || "新会话"}
                  onKeyDown={(e) => {
                    if (e.key === "Enter") onOpen(s.id);
                  }}
                >
                  <div className="session-title">{s.title || "新会话"}</div>
                  <div className="session-meta">
                    <span>{when(s.updated_at)}</span>
                    {typeof s.n === "number" ? <span>{s.n} 条</span> : null}
                  </div>
                  <button
                    className="session-del"
                    title="删除会话"
                    onClick={(e) => {
                      e.stopPropagation();
                      onDelete(s.id);
                    }}
                  >
                    ×
                  </button>
                </div>
              ))
            )}
          </div>
        </>
      ) : (
        <FileTree
          rootName={rootName}
          activePath={activePath}
          refreshKey={fsRefreshKey}
          onOpen={onOpenFile}
          onWorkspaceSwitched={onWorkspaceSwitched}
        />
      )}

      <div className="sidebar-foot">
        <button className="btn-settings" onClick={onOpenSettings} title="设置">
          <svg viewBox="0 0 16 16" width="15" height="15" fill="none" stroke="currentColor" strokeWidth="1.4">
            <circle cx="8" cy="8" r="2.3" />
            <path
              d="M8 1.8v1.4M8 12.8v1.4M1.8 8h1.4M12.8 8h1.4M3.7 3.7l1 1M11.3 11.3l1 1M12.3 3.7l-1 1M4.7 11.3l-1 1"
              strokeLinecap="round"
            />
          </svg>
          <span className="btn-name">设置</span>
          <span className="settings-ver">v0.1</span>
        </button>
      </div>
    </aside>
  );
}
