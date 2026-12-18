import { useEffect, useRef, useState } from "react";
import { runShell } from "../api/client";

interface Line {
  kind: "cmd" | "out" | "err";
  text: string;
}

/** 右侧「终端」视图：在工作区里执行单条 shell 命令，展示输出。 */
export function TerminalView() {
  const [cwd, setCwd] = useState("");
  const [input, setInput] = useState("");
  const [lines, setLines] = useState<Line[]>([]);
  const [running, setRunning] = useState(false);
  const [history, setHistory] = useState<string[]>([]);
  const [histIdx, setHistIdx] = useState(-1);
  const scrollRef = useRef<HTMLDivElement | null>(null);
  const inputRef = useRef<HTMLInputElement | null>(null);

  useEffect(() => {
    scrollRef.current?.scrollTo({ top: scrollRef.current.scrollHeight });
  }, [lines]);

  const push = (l: Line) => setLines((prev) => [...prev, l]);

  const exec = async (raw: string) => {
    const cmd = raw.trim();
    if (!cmd || running) return;
    setRunning(true);
    push({ kind: "cmd", text: `$ ${cmd}` });
    setHistory((h) => [cmd, ...h]);
    setHistIdx(-1);
    setInput("");
    try {
      const res = await runShell(cmd, cwd);
      if (res.cwd) setCwd(res.cwd);
      if (res.output) push({ kind: "out", text: res.output });
      if (res.error) push({ kind: "err", text: res.error });
      else if (!res.ok) push({ kind: "err", text: `(exit=${res.code})` });
    } catch (e) {
      push({ kind: "err", text: `请求失败：${e instanceof Error ? e.message : String(e)}` });
    } finally {
      setRunning(false);
    }
  };

  const onKeyDown = (e: React.KeyboardEvent<HTMLInputElement>) => {
    if (e.key === "Enter") {
      e.preventDefault();
      void exec(input);
    } else if (e.key === "ArrowUp") {
      e.preventDefault();
      const next = Math.min(histIdx + 1, history.length - 1);
      if (history[next] !== undefined) {
        setHistIdx(next);
        setInput(history[next]);
      }
    } else if (e.key === "ArrowDown") {
      e.preventDefault();
      const next = histIdx - 1;
      if (next < 0) {
        setHistIdx(-1);
        setInput("");
      } else {
        setHistIdx(next);
        setInput(history[next]);
      }
    }
  };

  return (
    <div className="term">
      <div className="term-body" ref={scrollRef} onClick={() => inputRef.current?.focus()}>
        {lines.length === 0 ? (
          <div className="term-hint">
            在工作区里执行命令，例如：
            <br />
            <code>git status</code> · <code>ls</code> · <code>pip list</code>
          </div>
        ) : (
          lines.map((l, i) => (
            <pre key={i} className={`term-line ${l.kind}`}>
              {l.text}
            </pre>
          ))
        )}
      </div>
      <div className="term-prompt">
        <span className="term-cwd">{cwd || "workspace"}</span>
        <span className="term-dollar">$</span>
        <input
          ref={inputRef}
          className="term-input"
          value={input}
          onChange={(e) => setInput(e.target.value)}
          onKeyDown={onKeyDown}
          placeholder={running ? "执行中…" : "输入命令，回车执行"}
          disabled={running}
          spellCheck={false}
          autoCapitalize="off"
          autoComplete="off"
        />
      </div>
    </div>
  );
}
