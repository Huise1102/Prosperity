import type { HarnessEvent, ModelInfo, Session } from "../types";
import { getServerUrl } from "../config";

/** 同源部署时为空；手机 App 里是用户在设置里填的局域网地址 */
const base = () => getServerUrl();

async function json<T>(url: string, init?: RequestInit): Promise<T> {
  const res = await fetch(base() + url, init);
  if (!res.ok) {
    const text = await res.text();
    throw new Error(`${res.status} ${text.slice(0, 300)}`);
  }
  return (await res.json()) as T;
}

export async function fetchModels(refresh = false): Promise<{ default: string; models: ModelInfo[] }> {
  return json(`/api/models${refresh ? "?refresh=true" : ""}`);
}

export async function fetchSessions(): Promise<{ sessions: Session[] }> {
  return json("/api/sessions");
}

export async function createSession(title: string, modelId?: string): Promise<Session> {
  return json("/api/sessions", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ title, model_id: modelId }),
  });
}

export async function deleteSession(id: string): Promise<void> {
  await json(`/api/sessions/${encodeURIComponent(id)}`, { method: "DELETE" });
}

export async function fetchMessages(
  id: string,
): Promise<{ session_id: string; messages: { role: string; content: string; reasoning: string }[] }> {
  return json(`/api/sessions/${encodeURIComponent(id)}/messages`);
}

export async function cancelRun(runId: string): Promise<void> {
  try {
    await fetch(`${base()}/api/chat/${encodeURIComponent(runId)}/cancel`, { method: "POST" });
  } catch {
    /* 尽力而为：断开连接本身也会取消 */
  }
}

function parseSSEBlock(raw: string): HarnessEvent | null {
  let data = "";
  for (const line of raw.split("\n")) {
    const trimmed = line.trimStart();
    if (trimmed.startsWith(":")) continue; // 注释 / 心跳
    if (trimmed.startsWith("data:")) {
      const piece = trimmed.slice(5).replace(/^ /, "");
      data += (data ? "\n" : "") + piece;
    }
  }
  if (!data) return null;
  try {
    return JSON.parse(data) as HarnessEvent;
  } catch {
    return null;
  }
}

export interface StreamOptions {
  signal: AbortSignal;
  onSession?: (sessionId: string) => void;
}

/**
 * 用 fetch + ReadableStream 手解析 SSE（EventSource 只支持 GET，带不了请求体）。
 * 中断 = abort()，同时后端会在生成器退出时关掉上游连接。
 */
export async function* streamChat(
  body: { input: string; session_id?: string | null; model_id?: string },
  opts: StreamOptions,
): AsyncGenerator<HarnessEvent> {
  const res = await fetch(`${base()}/api/chat`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
    signal: opts.signal,
  });

  if (!res.ok || !res.body) {
    throw new Error(`${res.status} ${(await res.text()).slice(0, 300)}`);
  }
  const sid = res.headers.get("x-session-id");
  if (sid) opts.onSession?.(sid);

  const reader = res.body.getReader();
  const decoder = new TextDecoder("utf-8");
  let buffer = "";

  try {
    for (;;) {
      const { done, value } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });

      let idx: number;
      while ((idx = buffer.indexOf("\n\n")) >= 0) {
        const raw = buffer.slice(0, idx);
        buffer = buffer.slice(idx + 2);
        const ev = parseSSEBlock(raw);
        if (ev) yield ev;
      }
    }
  } finally {
    reader.releaseLock();
  }
}
