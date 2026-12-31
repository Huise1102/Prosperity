import { useCallback, useEffect, useRef, useState } from "react";
import { fetchTree, fetchWorkspace, searchFiles, switchWorkspace } from "../api/client";
import type { FsEntry } from "../types";

interface Props {
  rootName?: string;
  activePath: string | null;
  refreshKey: number;
  onOpen: (path: string) => void;
  /** 切换工作区成功后通知外层：重新拉工作区信息、清预览 */
  onWorkspaceSwitched?: () => void;
}

const FolderIcon = (
  <svg viewBox="0 0 16 16" width="14" height="14" fill="none" aria-hidden="true">
    <path
      d="M2 4.6c0-.7.6-1.3 1.3-1.3h2.9l1.2 1.4h4.3c.7 0 1.3.6 1.3 1.3v5.4c0 .7-.6 1.3-1.3 1.3H3.3c-.7 0-1.3-.6-1.3-1.3V4.6Z"
      stroke="currentColor"
      strokeWidth="1.2"
      strokeLinejoin="round"
    />
  </svg>
);

const FileIcon = (
  <svg viewBox="0 0 16 16" width="14" height="14" fill="none" aria-hidden="true">
    <path d="M4 2.6h5l3 3v7.8H4V2.6Z" stroke="currentColor" strokeWidth="1.2" strokeLinejoin="round" />
    <path d="M9 2.7v3h3" stroke="currentColor" strokeWidth="1.2" strokeLinejoin="round" />
  </svg>
);

const CaretIcon = ({ open }: { open: boolean }) => (
  <svg
    className={`tree-caret${open ? " open" : ""}`}
    viewBox="0 0 10 10"
    width="10"
    height="10"
    aria-hidden="true"
  >
    <path d="M3.4 2.2 7 5l-3.6 2.8" fill="none" stroke="currentColor" strokeWidth="1.3" strokeLinecap="round" strokeLinejoin="round" />
  </svg>
);

export function fmtSize(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(bytes < 10240 ? 1 : 0)} KB`;
  return `${(bytes / 1024 / 1024).toFixed(1)} MB`;
}

export function FileTree({ rootName, activePath, refreshKey, onOpen, onWorkspaceSwitched }: Props) {
  const [dirs, setDirs] = useState<Record<string, FsEntry[]>>({});
  const [expanded, setExpanded] = useState<Set<string>>(() => new Set([""]));
  const [loading, setLoading] = useState<Set<string>>(() => new Set());
  const [error, setError] = useState("");
  const [query, setQuery] = useState("");
  const [hits, setHits] = useState<FsEntry[] | null>(null);
  const [open, setOpen] = useState(false);
  // 切换工作区弹窗
  const [picker, setPicker] = useState(false);
  const [pathInput, setPathInput] = useState("");
  const [recent, setRecent] = useState<string[]>([]);
  const [switching, setSwitching] = useState(false);
  const [switchErr, setSwitchErr] = useState("");
  const busy = useRef<Set<string>>(new Set());

  const load = useCallback(async (path: string) => {
    if (busy.current.has(path)) return;
    busy.current.add(path);
    setLoading((prev) => new Set(prev).add(path));
    try {
      const data = await fetchTree(path);
      setDirs((prev) => ({ ...prev, [path]: data.entries }));
      setError("");
    } catch (exc) {
      setError(String(exc instanceof Error ? exc.message : exc));
    } finally {
      busy.current.delete(path);
      setLoading((prev) => {
        const next = new Set(prev);
        next.delete(path);
        return next;
      });
    }
  }, []);

  // 首次 / 手动刷新：重头拉一遍，保留展开状态
  useEffect(() => {
    setDirs({});
    const roots = [""].concat([...expanded].filter(Boolean));
    void Promise.all(roots.map((p) => load(p)));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [refreshKey, load]);

  // 搜索：去抖，只搜文件名
  useEffect(() => {
    const needle = query.trim();
    if (needle.length < 2) {
      setHits(null);
      setOpen(false);
      return;
    }
    const timer = setTimeout(() => {
      setOpen(true);
      searchFiles(needle)
        .then((data) => setHits(data.results.filter((r) => r.kind === "file")))
        .catch((exc) => setError(String(exc)));
    }, 220);
    return () => clearTimeout(timer);
  }, [query]);

  const doSwitch = useCallback(
    async (path: string) => {
      const target = path.trim();
      if (!target || switching) return;
      setSwitching(true);
      setSwitchErr("");
      try {
        await switchWorkspace(target);
        // 换了根：目录缓存、展开状态、搜索结果全部作废，只重拉根目录
        setDirs({});
        setExpanded(new Set([""]));
        setHits(null);
        setQuery("");
        setPicker(false);
        onWorkspaceSwitched?.();
        void load("");
      } catch (exc) {
        setSwitchErr(String(exc instanceof Error ? exc.message : exc));
      } finally {
        setSwitching(false);
      }
    },
    [load, onWorkspaceSwitched, switching],
  );

  // 切换工作区：桌面壳直接弹系统原生「选择文件夹」，取消或浏览器环境才退回自研弹窗
  const openPicker = useCallback(async () => {
    const pick = window.desktop?.chooseDirectory;
    if (pick) {
      try {
        const chosen = await pick();
        if (chosen) {
          await doSwitch(chosen);
          return;
        }
      } catch {
        /* 原生框不可用就退回弹窗 */
      }
    }
    setPicker(true);
    setSwitchErr("");
    try {
      const ws = await fetchWorkspace();
      setRecent(ws.recent || []);
      setPathInput(ws.root);
    } catch {
      setRecent([]);
    }
  }, [doSwitch]);

  const browse = useCallback(async () => {
    const pick = window.desktop?.chooseDirectory;
    if (!pick) return;
    try {
      const chosen = await pick(pathInput || undefined);
      if (chosen) {
        setPathInput(chosen);
        await doSwitch(chosen);
      }
    } catch (exc) {
      setSwitchErr(String(exc instanceof Error ? exc.message : exc));
    }
  }, [doSwitch, pathInput]);

  const toggle = (path: string) => {
    setExpanded((prev) => {
      const next = new Set(prev);
      if (next.has(path)) next.delete(path);
      else {
        next.add(path);
        if (!dirs[path]) void load(path);
      }
      return next;
    });
  };

  const rows: JSX.Element[] = [];

  const walk = (parent: string, depth: number) => {
    const items = dirs[parent];
    if (!items) {
      if (loading.has(parent)) {
        rows.push(
          <div className="tree-note" key={`load-${parent || "root"}`} style={{ paddingLeft: 12 + depth * 14 }}>
            读取中…
          </div>,
        );
      }
      return;
    }
    if (items.length === 0) {
      rows.push(
        <div className="tree-note" key={`empty-${parent || "root"}`} style={{ paddingLeft: 12 + depth * 14 }}>
          空目录
        </div>,
      );
      return;
    }
    for (const entry of items) {
      const isDir = entry.kind === "dir";
      const isOpen = expanded.has(entry.path);
      rows.push(
        <div
          key={entry.path}
          className={`tree-row${activePath === entry.path ? " active" : ""}`}
          style={{ paddingLeft: 6 + depth * 14 }}
          onClick={() => (isDir ? toggle(entry.path) : onOpen(entry.path))}
          role="button"
          tabIndex={0}
          title={entry.path}
          onKeyDown={(e) => {
            if (e.key === "Enter") isDir ? toggle(entry.path) : onOpen(entry.path);
          }}
        >
          {isDir ? <CaretIcon open={isOpen} /> : <span className="tree-caret ghost" />}
          <span className={`tree-icon ${isDir ? "dir" : "file"}`}>{isDir ? FolderIcon : FileIcon}</span>
          <span className="tree-name">{entry.name}</span>
          {!isDir ? <span className="tree-size">{fmtSize(entry.size)}</span> : null}
        </div>,
      );
      if (isDir && isOpen) walk(entry.path, depth + 1);
    }
  };

  walk("", 0);

  return (
    <div className="filetree">
      <div className="tree-head">
        <button className="tree-root" title="切换工作区" onClick={() => void openPicker()}>
          <span className="tree-root-name">{rootName || "工作区"}</span>
          <svg viewBox="0 0 16 16" width="13" height="13" fill="none" aria-hidden="true">
            <path
              d="M3 5.5h9M9.6 3l2.6 2.5L9.6 8M13 10.5H4M6.4 8 3.8 10.5 6.4 13"
              stroke="currentColor"
              strokeWidth="1.3"
              strokeLinecap="round"
              strokeLinejoin="round"
            />
          </svg>
        </button>
        <div className="tree-search">
          <input
            value={query}
            placeholder="找文件…"
            spellCheck={false}
            onChange={(e) => setQuery(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Escape") setQuery("");
            }}
          />
        </div>
      </div>

      {error ? <div className="tree-error">{error}</div> : null}

      <div className="tree-body">
        {open && hits ? (
          hits.length === 0 ? (
            <div className="tree-note">没有匹配的文件</div>
          ) : (
            hits.map((hit) => (
              <div
                key={hit.path}
                className={`tree-row flat${activePath === hit.path ? " active" : ""}`}
                onClick={() => onOpen(hit.path)}
                title={hit.path}
                role="button"
                tabIndex={0}
              >
                <span className="tree-icon file">{FileIcon}</span>
                <span className="tree-name">{hit.name}</span>
                <span className="tree-path">{hit.path.split("/").slice(0, -1).join("/")}</span>
              </div>
            ))
          )
        ) : (
          rows
        )}
      </div>

      {picker ? (
        <div className="about-mask" onClick={() => setPicker(false)}>
          <div
            className="ws-picker"
            role="dialog"
            aria-modal="true"
            aria-label="切换工作区"
            onClick={(e) => e.stopPropagation()}
          >
            <div className="ws-picker-head">
              <strong>切换工作区</strong>
              <button className="btn-ghost tiny" onClick={() => setPicker(false)}>
                关闭
              </button>
            </div>
            <p className="ws-picker-hint">
              换一个目录继续干活：文件树、文件工具、自动检查都会跟着换根。切换后建议新建一个会话，
              免得旧会话的上下文还指着原来的项目。桌面版点左上角会直接弹系统文件夹选择框。
            </p>
            <label className="ws-picker-label" htmlFor="ws-path">
              目录绝对路径
            </label>
            <div className="ws-picker-row">
              <input
                id="ws-path"
                value={pathInput}
                spellCheck={false}
                placeholder="例如 D:\code\my-project"
                onChange={(e) => setPathInput(e.target.value)}
                onKeyDown={(e) => {
                  if (e.key === "Enter") void doSwitch(pathInput);
                }}
              />
              <button
                className="btn-primary tiny"
                disabled={switching}
                onClick={() => void doSwitch(pathInput)}
              >
                {switching ? "切换中…" : "切换"}
              </button>
            </div>
            {window.desktop?.chooseDirectory ? (
              <button className="btn-ghost tiny ws-browse" onClick={() => void browse()}>
                打开系统文件夹选择框…
              </button>
            ) : null}
            {switchErr ? <div className="ws-picker-error">{switchErr}</div> : null}
            {recent.length ? (
              <>
                <div className="ws-picker-label">最近用过</div>
                <div className="ws-picker-recent">
                  {recent.map((path) => (
                    <button
                      key={path}
                      className="ws-recent-item"
                      title={path}
                      onClick={() => void doSwitch(path)}
                    >
                      <span className="ws-recent-name">{path.split(/[\\/]/).filter(Boolean).pop()}</span>
                      <span className="ws-recent-path">{path}</span>
                    </button>
                  ))}
                </div>
              </>
            ) : null}
          </div>
        </div>
      ) : null}
    </div>
  );
}
