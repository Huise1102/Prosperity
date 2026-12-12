import { useEffect, useRef, useState } from "react";
import { Markdown } from "../markdown";
import type { Message } from "../types";

interface Props {
  messages: Message[];
  streaming: boolean;
}

function ThinkingBlock({ text }: { text: string }) {
  const [open, setOpen] = useState(false);
  const chars = text.length;
  return (
    <div className={`think${open ? " open" : ""}`}>
      <button className="think-head" onClick={() => setOpen((v) => !v)}>
        <span className="think-icon">{open ? "▾" : "▸"}</span>
        思考过程
        <span className="think-len">{chars} 字</span>
      </button>
      {open ? <div className="think-body">{text}</div> : null}
    </div>
  );
}

function Bubble({ msg, streaming }: { msg: Message; streaming: boolean }) {
  const [copied, setCopied] = useState(false);

  const copy = async () => {
    try {
      await navigator.clipboard.writeText(msg.content);
      setCopied(true);
      setTimeout(() => setCopied(false), 1200);
    } catch {
      /* 忽略 */
    }
  };

  if (msg.role === "user") {
    return (
      <div className="row user">
        <div className="bubble user-bubble">{msg.content}</div>
      </div>
    );
  }

  const waiting = streaming && !msg.content && !msg.reasoning;
  const empty = !msg.content && !msg.reasoning && !waiting && !msg.error;

  return (
    <div className="row assistant">
      <div className="avatar">AI</div>
      <div className="bubble assistant-bubble">
        {msg.reasoning ? <ThinkingBlock text={msg.reasoning} /> : null}

        {waiting ? (
          <div className="typing">
            <span />
            <span />
            <span />
          </div>
        ) : null}

        {empty ? <div className="muted">（没有内容返回，看下方错误）</div> : null}

        {msg.content ? <Markdown text={msg.content} streaming={streaming && !msg.finish} /> : null}

        {msg.error ? <div className="inline-error">{msg.error}</div> : null}

        <div className="bubble-foot">
          {msg.usage ? (
            <span>
              首字 {msg.usage.ttft_ms} ms · 入 {msg.usage.prompt_tokens} / 出 {msg.usage.completion_tokens} tok
            </span>
          ) : null}
          {msg.elapsed_ms ? <span>{(msg.elapsed_ms / 1000).toFixed(2)} s</span> : null}
          {msg.finish === "aborted" ? <span className="warn">已停止</span> : null}
          {msg.finish === "length" ? <span className="warn">达到 max_tokens</span> : null}
          {msg.content ? (
            <button className="btn-ghost tiny" onClick={copy}>
              {copied ? "已复制" : "复制"}
            </button>
          ) : null}
        </div>
      </div>
    </div>
  );
}

const SAMPLES = [
  "用三句话解释什么是 Agent Harness",
  "帮我写一个 Python 的快速排序，并解释时间复杂度",
  "把这段话改成更正式的邮件语气：明天开会别迟到",
];

export function MessageList({ messages, streaming }: Props) {
  const endRef = useRef<HTMLDivElement | null>(null);
  const boxRef = useRef<HTMLDivElement | null>(null);
  const pinnedRef = useRef(true);

  useEffect(() => {
    const box = boxRef.current;
    if (!box) return;
    const onScroll = () => {
      pinnedRef.current = box.scrollHeight - box.scrollTop - box.clientHeight < 80;
    };
    box.addEventListener("scroll", onScroll);
    return () => box.removeEventListener("scroll", onScroll);
  }, []);

  useEffect(() => {
    if (pinnedRef.current) {
      endRef.current?.scrollIntoView({ block: "end" });
    }
  }, [messages]);

  if (messages.length === 0) {
    return (
      <div className="empty">
        <div className="empty-title">选一个模型，直接问</div>
        <div className="empty-sub">
          本地 Ollama / AutoDL 上的 vLLM / 云端 API —— 三边走同一套事件流
        </div>
        <div className="samples">
          {SAMPLES.map((s) => (
            <div className="sample" key={s}>
              {s}
            </div>
          ))}
        </div>
      </div>
    );
  }

  return (
    <div className="messages" ref={boxRef}>
      {messages.map((m) => (
        <Bubble key={m.id} msg={m} streaming={streaming} />
      ))}
      <div ref={endRef} />
    </div>
  );
}
