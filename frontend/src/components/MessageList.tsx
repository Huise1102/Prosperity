import { useEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { Markdown } from "../markdown";
import { usePrefs } from "../settings";
import type { ChangeInfo, Message, PlanItem, ToolRun, TraceInfo, TraceNodeInfo } from "../types";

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

function PlanCard({ plan }: { plan: PlanItem[] }) {
  const total = plan.length;
  const done = plan.filter((i) => i.status === "completed").length;
  return (
    <div className="plan-card">
      <div className="plan-head">
        <span className="plan-title">任务清单</span>
        <span className="plan-count">
          已完成 {done}/{total}
        </span>
      </div>
      <ul className="plan-list">
        {plan.map((item, i) => (
          <li
            key={`${i}-${item.content}`}
            className={`plan-item ${item.status === "completed" ? "done" : item.status === "in_progress" ? "run" : "todo"}`}
          >
            <span className="plan-dot" aria-hidden="true" />
            <span className="plan-text">{item.content}</span>
          </li>
        ))}
      </ul>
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

const TRACE_LABELS: Record<string, string> = {
  context: "上下文装配",
  model_call: "模型调用",
  tool_call: "工具执行",
  checks: "自动检查",
  guard: "守卫纠正",
  plan: "任务清单",
};

const GUARD_REASONS: Record<string, string> = {
  edit: "改动没有落盘",
  realtime: "实时信息没有取证",
  repeat: "回答与上轮重复",
  digits: "数字缺少正文依据",
  place: "地点缺少依据",
  checks: "自动检查未通过",
  repeat_tool: "工具调用重复",
};

/** 节点一行摘要：没命中已知类型就只显示耗时，不编造文案 */
function describeNode(n: TraceNodeInfo): string {
  const inp = (n.input || {}) as Record<string, unknown>;
  const out = (n.output || {}) as Record<string, unknown>;
  if (n.node === "context") {
    return `${Number(inp.history || 0)} 条历史 → 入模 ${Number(out.messages || 0)} 条`;
  }
  if (n.node === "session") {
    const parts = [`历史 ${Number(out.history || 0)} 条`, `权限 ${String(inp.permission || "workspace")}`];
    if (out.compacted) parts.push("已压缩");
    if (Number(out.plan || 0)) parts.push(`沿用清单 ${Number(out.plan)} 项`);
    return parts.join(" · ");
  }
  if (n.node === "intent") {
    const hits: string[] = [];
    if (out.realtime) hits.push("实时信息");
    if (out.edit) hits.push("文件改动");
    if (out.followup) hits.push("承接追问");
    if (out.md_notice) hits.push("Markdown 约束");
    return hits.length ? `命中：${hits.join(" / ")}` : "未命中特殊意图，直接回答";
  }
  if (n.node === "finalize") {
    return `收尾：${String(inp.finish || "stop")} · 共 ${Number(out.steps || 0)} 轮 · 守卫 ${
      Number(out.guards || 0)
    } 次`;
  }
  if (n.node === "model_call") {
    const parts = [`第 ${Number(inp.round || 1)} 轮`, `${Number(out.chars || 0)} 字`];
    if (Number(out.tool_calls)) parts.push(`${Number(out.tool_calls)} 次工具调用`);
    return parts.join(" · ");
  }
  if (n.node === "tool_call") {
    return `${String(inp.name || "tool")} → ${out.ok ? "成功" : "失败"}`;
  }
  if (n.node === "checks") {
    const cmds = Array.isArray(inp.commands) ? (inp.commands as string[]) : [];
    const elapsed = Number(n.elapsed_ms || 0);
    const label = cmds.length ? cmds.join("；") : "没有可跑的检查";
    return `${label} → ${out.ok ? "通过" : "未通过"} · ${(elapsed / 1000).toFixed(2)}s`;
  }
  if (n.node === "plan") {
    const count = Array.isArray(out.items) ? (out.items as unknown[]).length : Number(inp.items || 0);
    return `第 ${Number(inp.round || 1)} 轮更新 · ${count} 项`;
  }
  if (n.node === "guard") {
    const reason = String(inp.reason || "");
    const nums = Array.isArray(out.numbers) ? (out.numbers as string[]) : [];
    const places = Array.isArray(out.places) ? (out.places as string[]) : [];
    const marks = [...nums, ...places];
    const detail = marks.length ? `（${marks.join("、")}）` : "";
    return `${GUARD_REASONS[reason] || reason}${detail} → 追加纠正轮`;
  }
  return "";
}

function TraceModal({ trace, onClose }: { trace: TraceInfo; onClose: () => void }) {
  const nodes = trace.nodes || [];
  // 上下文节点里记着本轮注入的技能策略：on_demand 只下发菜单，容易看成「技能全量塞进去了」
  // compacted 记在 input 侧、消息数记在 output 侧，两半合起来看
  const ctxNode = nodes.find((n) => n.node === "context");
  const ctx = {
    ...((ctxNode?.input || {}) as Record<string, unknown>),
    ...((ctxNode?.output || {}) as Record<string, unknown>),
  } as Record<string, unknown>;
  const skillIds = Array.isArray(ctx.skill_ids) ? (ctx.skill_ids as string[]) : [];
  const skillNote =
    skillIds.length && ctx.skill_mode === "on_demand"
      ? `技能：${skillIds.join("、")} —— 只下发了名称与描述，正文由模型按需 load_skill 拉取`
      : skillIds.length && ctx.skill_mode === "inline"
        ? `技能：${skillIds.join("、")} —— 当前模型无工具，已整份注入`
        : "";

  // 自动检查失败时把回灌的错误摘要提到顶部：这是这一轮「为什么又多跑了一轮」的答案
  const failedCheck = nodes.find(
    (n) => n.node === "checks" && !(n.output as Record<string, unknown> | undefined)?.ok,
  );
  const checkDigest = failedCheck
    ? String((failedCheck.output as Record<string, unknown> | undefined)?.digest || "")
    : "";

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") onClose();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose]);

  return createPortal(
    <div
      className="about-mask"
      onMouseDown={(e) => {
        if (e.target === e.currentTarget) onClose();
      }}
    >
      <div className="trace-modal" role="dialog" aria-modal="true" aria-label="执行轨迹">
        <div className="trace-modal-head">
          <div>
            <div className="about-title">执行轨迹</div>
            <div className="about-sub">
              {trace.model || "未知模型"}
              {trace.created_at ? ` · ${new Date(trace.created_at).toLocaleString()}` : ""}
            </div>
          </div>
          <button className="btn-ghost tiny" onClick={onClose}>
            关闭
          </button>
        </div>

        <div className="trace-metrics">
          <span>
            <strong>{nodes.length}</strong> 步链路
          </span>
          <span>
            <strong>{trace.steps || 0}</strong> 轮模型调用
          </span>
          <span>
            <strong>{trace.tool_calls || 0}</strong> 次工具
          </span>
          <span>
            <strong>{((trace.elapsed_ms || 0) / 1000).toFixed(2)}</strong> s 总耗时
          </span>
          {trace.usage ? (
            <span>
              入 <strong>{trace.usage.prompt_tokens}</strong> / 出{" "}
              <strong>{trace.usage.completion_tokens}</strong> tok
            </span>
          ) : null}
          <span className="trace-model">{trace.trace_id}</span>
        </div>

        {skillNote ? <div className="trace-hint">{skillNote}</div> : null}
        {ctx.compacted ? (
          <div className="trace-hint">
            本轮已压缩更早历史：保留最近 3 轮原文，其余压成摘要（摘要随 system 注入）
          </div>
        ) : null}
        {checkDigest ? (
          <div className="trace-hint">
            自动检查未通过，以下摘要已回灌并追加纠正轮：
            <pre className="trace-hint-pre">{checkDigest}</pre>
          </div>
        ) : null}

        <div className="trace-body">
          <ol className="trace-steps">
            {nodes.map((n, i) => (
              <li className="trace-step" key={`${n.node}-${i}`}>
                <span className="trace-index">{String(i + 1).padStart(2, "0")}</span>
                <div className="trace-step-body">
                  <div className="trace-step-head">
                    <strong>{TRACE_LABELS[n.node] || n.node}</strong>
                    <code>{n.node}</code>
                    <span className="trace-step-ms">
                      {Number(n.elapsed_ms || 0).toFixed(1)} ms
                    </span>
                  </div>
                  <div className="trace-step-sub">{describeNode(n)}</div>
                  {n.input || n.output ? (
                    <details className="trace-io">
                      <summary>节点输入 / 输出</summary>
                      {n.input ? (
                        <>
                          <div className="tool-label">输入</div>
                          <pre>{JSON.stringify(n.input, null, 2)}</pre>
                        </>
                      ) : null}
                      {n.output ? (
                        <>
                          <div className="tool-label">输出</div>
                          <pre>{JSON.stringify(n.output, null, 2)}</pre>
                        </>
                      ) : null}
                    </details>
                  ) : null}
                </div>
              </li>
            ))}
            {nodes.length === 0 ? <li className="muted">这一轮没有轨迹节点。</li> : null}
          </ol>
          <details className="trace-raw">
            <summary>查看完整 Trace 数据</summary>
            <pre>{JSON.stringify(trace, null, 2)}</pre>
          </details>
        </div>
      </div>
    </div>,
    document.body,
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
  const [traceOpen, setTraceOpen] = useState(false);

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

  const hasPlan = Boolean(msg.plan?.length);
  const waiting = streaming && !msg.content && !msg.reasoning && !msg.tools?.length && !hasPlan;
  const empty =
    !msg.content && !msg.reasoning && !waiting && !msg.error && !msg.tools?.length && !hasPlan;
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

        {hasPlan ? <PlanCard plan={msg.plan || []} /> : null}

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
          {msg.trace ? (
            <button className="btn-ghost tiny" onClick={() => setTraceOpen(true)}>
              Trace
            </button>
          ) : null}
        </div>
        {msg.trace && traceOpen ? (
          <TraceModal trace={msg.trace} onClose={() => setTraceOpen(false)} />
        ) : null}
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
