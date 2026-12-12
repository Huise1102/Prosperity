import type { Session } from "../types";

interface Props {
  sessions: Session[];
  currentId: string | null;
  onNew: () => void;
  onOpen: (id: string) => void;
  onDelete: (id: string) => void;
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

export function Sidebar({ sessions, currentId, onNew, onOpen, onDelete, className }: Props) {
  return (
    <aside className={`sidebar${className ? ` ${className}` : ""}`}>
      <div className="brand">
        <span className="brand-mark">P</span>
        <div>
          <div className="brand-name">Prosperity</div>
          <div className="brand-sub">Agent Harness</div>
        </div>
      </div>

      <button className="btn-new" onClick={onNew}>
        + 新建会话
      </button>

      <div className="session-list">
        {sessions.length === 0 ? (
          <div className="session-empty">还没有会话</div>
        ) : (
          sessions.map((s) => (
            <div
              key={s.id}
              className={`session${s.id === currentId ? " active" : ""}`}
              onClick={() => onOpen(s.id)}
              role="button"
              tabIndex={0}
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

      <div className="sidebar-foot">
        <span className="pill">v0.1</span>
        <span className="hint">本地 · AutoDL · API</span>
      </div>
    </aside>
  );
}
