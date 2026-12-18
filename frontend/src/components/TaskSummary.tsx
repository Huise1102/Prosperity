import { useMemo } from "react";
import type { ChangeGroup, Message } from "../types";

interface Props {
  messages: Message[];
  groups: ChangeGroup[];
}

/** 右侧「任务摘要」视图：汇总当前会话的进展、工具调用与文件改动。 */
export function TaskSummary({ messages, groups }: Props) {
  const stats = useMemo(() => {
    const assistantMsgs = messages.filter((m) => m.role === "assistant");
    const toolCalls = messages.flatMap((m) => m.tools || []);
    const okCalls = toolCalls.filter((t) => t.ok);
    const changedFiles = groups.filter((g) => g.changes?.length);

    let totalAdded = 0;
    let totalRemoved = 0;
    let created = 0;
    for (const m of messages) {
      for (const c of m.changes || []) {
        totalAdded += c.added || 0;
        totalRemoved += c.removed || 0;
        if (c.created) created += 1;
      }
    }

    const totalTokens = assistantMsgs.reduce(
      (acc, m) => acc + (m.usage?.prompt_tokens || 0) + (m.usage?.completion_tokens || 0),
      0,
    );

    return {
      rounds: assistantMsgs.length,
      toolCalls: toolCalls.length,
      okCalls: okCalls.length,
      changedFiles: changedFiles.length,
      totalAdded,
      totalRemoved,
      created,
      totalTokens,
    };
  }, [messages, groups]);

  const tools = useMemo(() => {
    const map = new Map<string, { ok: number; fail: number; pending: number }>();
    for (const t of messages.flatMap((m) => m.tools || [])) {
      const cur = map.get(t.name) || { ok: 0, fail: 0, pending: 0 };
      if (t.ok === undefined) cur.pending += 1;
      else if (t.ok) cur.ok += 1;
      else cur.fail += 1;
      map.set(t.name, cur);
    }
    return [...map.entries()];
  }, [messages]);

  const hasActivity = stats.rounds > 0 || stats.toolCalls > 0 || stats.changedFiles > 0;

  return (
    <div className="summary">
      {!hasActivity ? (
        <div className="summary-empty">
          <p>当前会话还没有任务活动。</p>
          <p>在对话框里给 Agent 派个活，执行过程和产物会汇总在这里。</p>
        </div>
      ) : (
        <>
          <div className="summary-grid">
            <div className="summary-cell">
              <span className="summary-num">{stats.rounds}</span>
              <span className="summary-label">回答轮次</span>
            </div>
            <div className="summary-cell">
              <span className="summary-num">{stats.okCalls}</span>
              <span className="summary-label">工具成功</span>
            </div>
            <div className="summary-cell">
              <span className="summary-num">{stats.changedFiles}</span>
              <span className="summary-label">改动文件</span>
            </div>
            <div className="summary-cell">
              <span className="summary-num">{stats.totalTokens}</span>
              <span className="summary-label">消耗 token</span>
            </div>
          </div>

          {stats.created > 0 || stats.totalAdded > 0 || stats.totalRemoved > 0 ? (
            <div className="summary-section">
              <div className="summary-head">改动统计</div>
              <div className="summary-row">
                <span>新建文件</span>
                <span className="ok-text">+{stats.created}</span>
              </div>
              <div className="summary-row">
                <span>新增行数</span>
                <span className="ok-text">+{stats.totalAdded}</span>
              </div>
              <div className="summary-row">
                <span>删除行数</span>
                <span className="err-text">−{stats.totalRemoved}</span>
              </div>
            </div>
          ) : null}

          {tools.length > 0 ? (
            <div className="summary-section">
              <div className="summary-head">工具调用</div>
              {tools.map(([name, s]) => (
                <div className="summary-row" key={name}>
                  <span className="summary-tool">{name}</span>
                  <span className="summary-tool-stat">
                    {s.ok > 0 ? <span className="ok-text">✓{s.ok}</span> : null}
                    {s.fail > 0 ? <span className="err-text"> ✗{s.fail}</span> : null}
                    {s.pending > 0 ? <span className="muted"> …{s.pending}</span> : null}
                  </span>
                </div>
              ))}
            </div>
          ) : null}
        </>
      )}
    </div>
  );
}
