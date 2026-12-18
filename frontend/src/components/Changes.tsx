import { useCallback, useEffect, useState } from "react";
import { fetchChange } from "../api/client";
import type { ChangeDetail, ChangeGroup, ChangeInfo } from "../types";

interface Props {
  groups: ChangeGroup[];
  loading: boolean;
  error?: string;
  /** 从对话卡片跳过来时要展开的那一条改动 */
  focusId?: string | null;
  onOpenFile: (path: string) => void;
  onRefresh: () => void;
  onRevertFile: (path: string) => Promise<void>;
  onRevertAll: () => Promise<void>;
}

function clock(ts?: number): string {
  if (!ts) return "";
  const d = new Date(ts * 1000);
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`;
}

function DiffView({ text }: { text: string }) {
  const lines = text.replace(/\r\n/g, "\n").split("\n");
  return (
    <div className="diff">
      {lines.map((line, i) => {
        let kind = "";
        if (line.startsWith("+++") || line.startsWith("---")) kind = "file";
        else if (line.startsWith("@@")) kind = "hunk";
        else if (line.startsWith("+")) kind = "add";
        else if (line.startsWith("-")) kind = "del";
        return (
          <div className={`diff-line${kind ? ` ${kind}` : ""}`} key={i}>
            {line || " "}
          </div>
        );
      })}
    </div>
  );
}

/** 两次点击才真正执行，避免手滑把一轮活白干 */
function ConfirmButton({
  label,
  confirmLabel,
  className,
  onConfirm,
  disabled,
}: {
  label: string;
  confirmLabel: string;
  className?: string;
  onConfirm: () => Promise<void>;
  disabled?: boolean;
}) {
  const [armed, setArmed] = useState(false);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    if (!armed) return;
    const timer = setTimeout(() => setArmed(false), 4000);
    return () => clearTimeout(timer);
  }, [armed]);

  return (
    <button
      className={`btn-ghost tiny${armed ? " danger" : ""}${className ? ` ${className}` : ""}`}
      disabled={disabled || busy}
      onClick={async () => {
        if (!armed) {
          setArmed(true);
          return;
        }
        setArmed(false);
        setBusy(true);
        try {
          await onConfirm();
        } finally {
          setBusy(false);
        }
      }}
    >
      {busy ? "处理中…" : armed ? confirmLabel : label}
    </button>
  );
}

export function Changes({
  groups,
  loading,
  error,
  focusId,
  onOpenFile,
  onRefresh,
  onRevertFile,
  onRevertAll,
}: Props) {
  const [openPath, setOpenPath] = useState<string | null>(null);
  const [openChange, setOpenChange] = useState<string | null>(null);
  const [details, setDetails] = useState<Record<string, ChangeDetail>>({});
  const [diffError, setDiffError] = useState<Record<string, string>>({});

  const loadDiff = useCallback(
    (id: string) => {
      if (details[id]) return;
      fetchChange(id)
        .then((d) => setDetails((prev) => ({ ...prev, [id]: d })))
        .catch((exc) =>
          setDiffError((prev) => ({
            ...prev,
            [id]: String(exc instanceof Error ? exc.message : exc),
          })),
        );
    },
    [details],
  );

  // 从对话卡片点进来：定位到那条改动所在的文件并展开它
  useEffect(() => {
    if (!focusId) return;
    const group = groups.find((g) => g.changes.some((c) => c.id === focusId));
    if (!group) return;
    setOpenPath(group.path);
    setOpenChange(focusId);
    loadDiff(focusId);
  }, [focusId, groups, loadDiff]);

  if (!loading && groups.length === 0) {
    return (
      <div className="preview-pane empty">
        <div className="preview-empty">
          <div className="preview-empty-title">还没有改动</div>
          <div className="preview-empty-sub">
            模型用 write_file / edit_file 改过文件后，这里按文件列出来，展开看每次的时间线。
            <br />
            写工具要「设置 → 通用 → 权限」不是只读才可用。
          </div>
        </div>
      </div>
    );
  }

  const totalAdded = groups.reduce((n, g) => n + g.added, 0);
  const totalRemoved = groups.reduce((n, g) => n + g.removed, 0);

  return (
    <div className="preview-pane">
      <div className="changes-bar">
        <span>
          <b>{groups.length}</b> 个文件
        </span>
        <span className="changes-sum">
          <span className="tc-add">+{totalAdded}</span> <span className="tc-del">−{totalRemoved}</span>
        </span>
        <button className="iconbtn sm" onClick={onRefresh} title="刷新" aria-label="刷新改动列表">
          <svg viewBox="0 0 16 16" width="14" height="14" fill="none" aria-hidden="true">
            <path
              d="M13 8a5 5 0 1 1-1.6-3.7M13 3.2V6h-2.8"
              stroke="currentColor"
              strokeWidth="1.3"
              strokeLinecap="round"
              strokeLinejoin="round"
            />
          </svg>
        </button>
        <ConfirmButton
          label="全部撤销"
          confirmLabel="确认全部撤销？"
          className="revert-all"
          onConfirm={onRevertAll}
          disabled={loading}
        />
      </div>

      {error ? <div className="inline-error">{error}</div> : null}

      <div className="changes-body">
        {groups.map((group) => {
          const open = openPath === group.path;
          const rolledBack = group.changes[group.changes.length - 1]?.tool === "revert";
          return (
            <div className={`change${open ? " open" : ""}`} key={group.path}>
              <div className="change-head as-row">
                <button
                  className="change-main"
                  onClick={() => setOpenPath(open ? null : group.path)}
                  title={group.path}
                >
                  <span className="tool-icon">{open ? "▾" : "▸"}</span>
                  <span className="change-path">{group.path}</span>
                  {group.created ? <span className="tag ok xs">新建</span> : null}
                  {group.count > 1 ? <span className="tag xs">{group.count} 次</span> : null}
                  <span className="tc-add">+{group.added}</span>
                  <span className="tc-del">−{group.removed}</span>
                  <span className="change-time">{clock(group.last_at)}</span>
                </button>
                <button className="btn-ghost tiny" onClick={() => onOpenFile(group.path)}>
                  打开
                </button>
                {rolledBack ? null : (
                  <ConfirmButton
                    label="撤销"
                    confirmLabel="确认撤销？"
                    onConfirm={() => onRevertFile(group.path)}
                  />
                )}
              </div>

              {open ? (
                <div className="change-body">
                  <div className="timeline">
                    {group.changes
                      .slice()
                      .reverse()
                      .map((item: ChangeInfo) => {
                        const expanded = openChange === item.id;
                        const detail = details[item.id];
                        return (
                          <div className="tl" key={item.id}>
                            <button
                              className="tl-head"
                              onClick={() => {
                                const next = expanded ? null : item.id;
                                setOpenChange(next);
                                if (next) loadDiff(next);
                              }}
                            >
                              <span className="tool-icon">{expanded ? "▾" : "▸"}</span>
                              <span className="tl-time">{clock(item.created_at)}</span>
                              <span className={`tl-tool${item.tool === "revert" ? " revert" : ""}`}>
                                {item.tool === "revert" ? "回滚" : item.tool}
                              </span>
                              {item.created ? <span className="tag ok xs">新建</span> : null}
                              <span className="tc-add">+{item.added}</span>
                              <span className="tc-del">−{item.removed}</span>
                            </button>
                            {expanded ? (
                              <div className="tl-body">
                                {detail ? (
                                  <DiffView text={detail.diff} />
                                ) : diffError[item.id] ? (
                                  <div className="inline-error">{diffError[item.id]}</div>
                                ) : (
                                  <div className="preview-note">读取 diff…</div>
                                )}
                              </div>
                            ) : null}
                          </div>
                        );
                      })}
                  </div>
                </div>
              ) : null}
            </div>
          );
        })}
      </div>
    </div>
  );
}
