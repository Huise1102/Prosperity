import { useEffect, useMemo, useState } from "react";
import { fetchFile, rawUrl } from "../api/client";
import { Markdown } from "../markdown";
import type { FsFile } from "../types";
import { fmtSize } from "./FileTree";

interface Props {
  path: string | null;
  onClose: () => void;
  onQuote: (path: string) => void;
  /** 外部让预览重新读一次（撤销改动、模型刚写完文件时） */
  refreshKey?: number;
}

const MAX_RENDER_LINES = 1500;

function stamp(sec: number): string {
  if (!sec) return "";
  const d = new Date(sec * 1000);
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${d.getMonth() + 1}/${d.getDate()} ${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

export function Preview({ path, onClose, onQuote, refreshKey = 0 }: Props) {
  const [file, setFile] = useState<FsFile | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const [mode, setMode] = useState<"preview" | "source">("preview");
  const [copied, setCopied] = useState(false);
  const [tick, setTick] = useState(0);

  useEffect(() => {
    if (!path) {
      setFile(null);
      return;
    }
    let alive = true;
    setLoading(true);
    setError("");
    fetchFile(path)
      .then((data) => {
        if (!alive) return;
        setFile(data);
        setMode("preview");
      })
      .catch((exc) => {
        if (alive) setError(String(exc instanceof Error ? exc.message : exc));
      })
      .finally(() => {
        if (alive) setLoading(false);
      });
    return () => {
      alive = false;
    };
  }, [path, tick, refreshKey]);

  const lines = useMemo(() => {
    if (!file?.content) return [];
    const rows = file.content.replace(/\r\n/g, "\n").split("\n");
    // 末尾换行不该多出一个空行号
    if (rows.length > 1 && rows[rows.length - 1] === "") rows.pop();
    return rows;
  }, [file]);

  const isMarkdown = file?.language === "markdown";
  const shown = lines.length > MAX_RENDER_LINES ? lines.slice(0, MAX_RENDER_LINES) : lines;

  const copy = () => {
    if (!file) return;
    void navigator.clipboard?.writeText(file.path).then(() => {
      setCopied(true);
      setTimeout(() => setCopied(false), 1400);
    });
  };

  if (!path) {
    return (
      <div className="preview-pane empty">
        <div className="preview-empty">
          <div className="preview-empty-title">文件预览</div>
          <div className="preview-empty-sub">
            在左侧「文件」里点一个文件；预览右上角可以把它引用进对话。
          </div>
        </div>
      </div>
    );
  }

  return (
    <div className="preview-pane">
      <div className="preview-head">
        <div className="preview-title" title={file?.path || path}>
          <span className="preview-name">{file?.name || path.split("/").pop()}</span>
          <span className="preview-path">{file?.path || path}</span>
        </div>
        <div className="preview-head-actions">
          <button className="iconbtn sm" onClick={() => setTick((v) => v + 1)} title="重新读取" aria-label="重新读取">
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
          <button className="btn-ghost tiny" onClick={copy} title="复制相对路径">
            {copied ? "已复制" : "路径"}
          </button>
          <button
            className="btn-primary tiny"
            onClick={() => file && onQuote(file.path)}
            disabled={!file || file.kind === "too_big"}
            title="把这个文件作为上下文发到对话里"
          >
            引用
          </button>
          <button className="btn-close" onClick={onClose} title="关闭预览" aria-label="关闭预览">
            ×
          </button>
        </div>
      </div>

      {file ? (
        <div className="preview-meta">
          <span className={`tag lang`}>{file.language}</span>
          <span>{fmtSize(file.size)}</span>
          {file.lines ? <span>{file.lines} 行</span> : null}
          <span className="preview-time">{stamp(file.mtime)}</span>
          {isMarkdown ? (
            <span className="seg mini">
              <button
                className={`seg-item${mode === "preview" ? " active" : ""}`}
                onClick={() => setMode("preview")}
              >
                预览
              </button>
              <button
                className={`seg-item${mode === "source" ? " active" : ""}`}
                onClick={() => setMode("source")}
              >
                源码
              </button>
            </span>
          ) : null}
        </div>
      ) : null}

      <div className="preview-body">
        {loading ? <div className="preview-note">读取中…</div> : null}
        {error ? <div className="inline-error">{error}</div> : null}

        {file && !loading ? (
          file.kind === "text" ? (
            isMarkdown && mode === "preview" ? (
              <div className="md preview-md">
                <Markdown text={file.content || ""} />
              </div>
            ) : (
              <>
                <div className="code-view">
                  {shown.map((line, i) => (
                    <div className="code-line" key={i}>
                      <span className="ln">{i + 1}</span>
                      <code>{line || " "}</code>
                    </div>
                  ))}
                </div>
                {file.truncated ? (
                  <div className="preview-note">文件超过 {fmtSize(256 * 1024)}，只显示了前一段。</div>
                ) : null}
                {lines.length > MAX_RENDER_LINES ? (
                  <div className="preview-note">
                    共 {lines.length} 行，只渲染前 {MAX_RENDER_LINES} 行。
                  </div>
                ) : null}
              </>
            )
          ) : file.kind === "image" ? (
            <div className="preview-image">
              <img src={rawUrl(file.path)} alt={file.name} />
            </div>
          ) : file.kind === "too_big" ? (
            <div className="preview-note">
              {fmtSize(file.size)} 太大了，不在预览里打开（文本上限 256KB）。
            </div>
          ) : (
            <div className="preview-note">
              二进制文件，{fmtSize(file.size)}。预览只处理文本和图片。
            </div>
          )
        ) : null}
      </div>
    </div>
  );
}
