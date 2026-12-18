import { useRef, useState } from "react";
import { streamChat } from "../api/client";

interface Turn {
  role: "user" | "assistant";
  text: string;
}

interface Props {
  modelId: string;
  onSession?: (id: string) => void;
}

/** 右侧「侧边对话」视图：独立对话，不打断主任务。 */
export function SideChat({ modelId, onSession }: Props) {
  const [turns, setTurns] = useState<Turn[]>([]);
  const [input, setInput] = useState("");
  const [busy, setBusy] = useState(false);
  const abortRef = useRef<AbortController | null>(null);

  const send = async () => {
    const text = input.trim();
    if (!text || busy || !modelId) return;
    setInput("");
    setBusy(true);
    setTurns((prev) => [...prev, { role: "user", text }, { role: "assistant", text: "" }]);

    const controller = new AbortController();
    abortRef.current = controller;

    try {
      for await (const ev of streamChat(
        { input: text, model_id: modelId },
        { signal: controller.signal, onSession: (id) => onSession?.(id) },
      )) {
        if (ev.type === "text") {
          setTurns((prev) => {
            const next = prev.slice();
            const last = next[next.length - 1];
            next[next.length - 1] = { ...last, text: last.text + ev.text };
            return next;
          });
        } else if (ev.type === "text_reset") {
          setTurns((prev) => {
            const next = prev.slice();
            const last = next[next.length - 1];
            next[next.length - 1] = { ...last, text: "" };
            return next;
          });
        } else if (ev.type === "error") {
          setTurns((prev) => {
            const next = prev.slice();
            const last = next[next.length - 1];
            next[next.length - 1] = { ...last, text: last.text || `⚠ ${ev.message}` };
            return next;
          });
        }
      }
    } catch (e) {
      if ((e as Error).name !== "AbortError") {
        setTurns((prev) => {
          const next = prev.slice();
          const last = next[next.length - 1];
          next[next.length - 1] = { ...last, text: last.text || `⚠ ${(e as Error).message}` };
          return next;
        });
      }
    } finally {
      setBusy(false);
      abortRef.current = null;
    }
  };

  return (
    <div className="sidechat">
      <div className="sidechat-body">
        {turns.length === 0 ? (
          <div className="sidechat-empty">
            基于当前上下文独立对话，不打断主任务。
            <br />
            当前模型：{modelId || "未选择"}
          </div>
        ) : (
          turns.map((t, i) => (
            <div key={i} className={`sidechat-msg ${t.role}`}>
              {t.text || (busy && i === turns.length - 1 ? "…" : "")}
            </div>
          ))
        )}
      </div>
      <div className="sidechat-input">
        <textarea
          value={input}
          onChange={(e) => setInput(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === "Enter" && !e.shiftKey) {
              e.preventDefault();
              void send();
            }
          }}
          placeholder="问点什么…（Enter 发送）"
          rows={2}
        />
        <button className="composer-send" onClick={() => void send()} disabled={busy || !input.trim()}>
          <svg viewBox="0 0 16 16" width="16" height="16" fill="none" stroke="currentColor" strokeWidth="1.5">
            <path d="M2 8l12-5-4 12-2.5-4.5L2 8Z" strokeLinejoin="round" />
          </svg>
        </button>
      </div>
    </div>
  );
}
