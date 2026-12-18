import { useCallback, useEffect, useRef, useState } from "react";
import { fetchTree, searchFiles } from "../api/client";
import type { FsEntry } from "../types";

interface Props {
  rootName?: string;
  activePath: string | null;
  refreshKey: number;
  onOpen: (path: string) => void;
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

export function FileTree({ rootName, activePath, refreshKey, onOpen }: Props) {
  const [dirs, setDirs] = useState<Record<string, FsEntry[]>>({});
  const [expanded, setExpanded] = useState<Set<string>>(() => new Set([""]));
  const [loading, setLoading] = useState<Set<string>>(() => new Set());
  const [error, setError] = useState("");
  const [query, setQuery] = useState("");
  const [hits, setHits] = useState<FsEntry[] | null>(null);
  const [open, setOpen] = useState(false);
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
        <span className="tree-root" title={rootName}>
          {rootName || "工作区"}
        </span>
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
    </div>
  );
}
