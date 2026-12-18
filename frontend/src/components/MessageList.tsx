import { useEffect, useRef, useState } from "react";
import { Markdown } from "../markdown";
import { usePrefs } from "../settings";
import type { ChangeInfo, Message, ToolRun } from "../types";

interface Props {
  messages: Message[];
  streaming: boolean;
  /** 点工具卡片上的「+N −M」→ 打开右侧改动面板 */
  onOpenChange: (id: string) => void;
}

function pretty(raw: string): string {
  try {
    return JSON.stringify(JSON.parse(raw), null, 2);
  } catch {
    return raw;
  }
}

function summarizeArgs(raw: string): string {
  try {
    const obj = JSON.parse(raw) as Record<string, unknown>;
    const parts = Object.entries(obj).map(([k, v]) => `${k}=${String(v)}`);
    if (!parts.length) return "()";
    const text = parts.join(", ");
    return text.length > 60 ? `${text.slice(0, 60)}…` : text;
  } catch {
    return raw.length > 60 ? `${raw.slice(0, 60)}…` : raw;
  }
}

function ToolCard({
  tool,
  change,
  onOpenChange,
}: {
  tool: ToolRun;
  change?: ChangeInfo;
  onOpenChange: (id: string) => void;
}) {
  const [open, setOpen] = useState(false);
  const pending = tool.ok === undefined;
  const state = pending ? "执行中" : tool.ok ? "完成" : "失败";

  return (
    <div className={`tool${pending ? " pending" : tool.ok ? " ok" : " err"}`}>
      <button className="tool-head" onClick={() => setOpen((v) => !v)}>
        <span className="tool-icon">{open ? "▾" : "▸"}</span>
        <span className="tool-name">{tool.name}</span>
        <span className="tool-args">{summarizeArgs(tool.args)}</span>
        <span className="tool-state">{state}</span>
      </button>
      {change ? (
        <button className="tool-change" onClick={() => onOpenChange(change.id)} title="看这次改动">
          <span className="tc-path">{change.path}</span>
          {change.created ? <span className="tag ok xs">新建</span> : null}
          <span className="tc-add">+{change.added}</span>
          <span className="tc-del">−{change.removed}</span>
          <span className="tc-more">看 diff</span>
        </button>
      ) : null}
      {open ? (
        <div className="tool-body">
          <div className="tool-label">参数</div>
          <pre>{pretty(tool.args)}</pre>
          {tool.result !== undefined ? (
            <>
              <div className="tool-label">结果</div>
              <pre>{tool.result}</pre>
            </>
          ) : null}
        </div>
      ) : null}
    </div>
  );
}

function ToolRuns({
  tools,
  changes,
  onOpenChange,
}: {
  tools: ToolRun[];
  changes?: ChangeInfo[];
  onOpenChange: (id: string) => void;
}) {
  const byCall = new Map((changes || []).map((c) => [c.call_id || "", c]));
  return (
    <div className="tools">
      {tools.map((t) => (
        <ToolCard key={t.id} tool={t} change={byCall.get(t.id)} onOpenChange={onOpenChange} />
      ))}
    </div>
  );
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

function Bubble({
  msg,
  streaming,
  onOpenChange,
}: {
  msg: Message;
  streaming: boolean;
  onOpenChange: (id: string) => void;
}) {
  const prefs = usePrefs();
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

  const waiting = streaming && !msg.content && !msg.reasoning && !msg.tools?.length;
  const empty =
    !msg.content && !msg.reasoning && !waiting && !msg.error && !msg.tools?.length;
  const showThinking = Boolean(msg.reasoning) && prefs.showReasoning;

  return (
    <div className="row assistant">
      <div className="assistant-meta">
        <img className="assistant-avatar" src="/brand.png" alt="Prosperity" />
        <span className="assistant-name">Prosperity</span>
      </div>
      <div className="bubble assistant-bubble">
        {showThinking ? <ThinkingBlock text={msg.reasoning || ""} /> : null}

        {msg.tools?.length ? (
          <ToolRuns tools={msg.tools} changes={msg.changes} onOpenChange={onOpenChange} />
        ) : null}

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
          {msg.finish === "tool_limit" ? <span className="warn">达到工具步数上限</span> : null}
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

export function MessageList({ messages, streaming, onOpenChange }: Props) {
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
        <div className="empty-title">模仿并非巅峰，而是创新的开端</div>
        <div className="empty-sub">Don't cry over the spilt milk.</div>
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
        <Bubble key={m.id} msg={m} streaming={streaming} onOpenChange={onOpenChange} />
      ))}
      <div ref={endRef} />
    </div>
  );
}
