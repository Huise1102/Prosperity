import { useCallback, useEffect, useRef, useState } from "react";
import {
  cancelRun,
  createSession,
  decideApproval,
  deleteSession,
  fetchMessages,
  fetchModels,
  fetchSessions,
  streamChat,
} from "../api/client";
import { getEnabledSkills, getPrefs } from "../settings";
import type { ApprovalInfo, Message, ModelInfo, Session } from "../types";

let seq = 0;
const uid = () => `m${++seq}-${Date.now().toString(36)}`;

// 上次选的模型：刷新/重开窗口后还停在同一个，避免每次都回到默认
const MODEL_KEY = "harness.modelId";

function storedModel(): string {
  try {
    return localStorage.getItem(MODEL_KEY) || "";
  } catch {
    return "";
  }
}

export interface ChatState {
  models: ModelInfo[];
  modelId: string;
  sessions: Session[];
  sessionId: string | null;
  messages: Message[];
  streaming: boolean;
  error: string | null;
  /** 每次收到 change 事件 +1：改动面板据此重新拉列表 */
  changesVersion: number;
  /** shell 跑完 +1：文件可能被命令改过，树和预览要重读 */
  fsVersion: number;
  /** 挂起中的写盘确认（一次只有一个：工具是串行执行的） */
  approval: ApprovalInfo | null;
  resolveApproval: (allow: boolean) => Promise<void>;
  setModelId: (id: string) => void;
  send: (input: string) => Promise<void>;
  stop: () => void;
  newSession: () => void;
  openSession: (id: string) => Promise<void>;
  removeSession: (id: string) => Promise<void>;
  reloadModels: (refresh?: boolean) => Promise<void>;
  dismissError: () => void;
}

export function useChat(): ChatState {
  const [models, setModels] = useState<ModelInfo[]>([]);
  const [modelId, setModelIdState] = useState<string>(storedModel);
  const [sessions, setSessions] = useState<Session[]>([]);
  const [sessionId, setSessionId] = useState<string | null>(null);
  const [messages, setMessages] = useState<Message[]>([]);
  const [streaming, setStreaming] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [changesVersion, setChangesVersion] = useState(0);
  const [approval, setApproval] = useState<ApprovalInfo | null>(null);
  const [fsVersion, setFsVersion] = useState(0);
  const toolNames = useRef<Map<string, string>>(new Map());

  const abortRef = useRef<AbortController | null>(null);
  const runIdRef = useRef<string | null>(null);

  const reloadModels = useCallback(async (refresh = false) => {
    try {
      const data = await fetchModels(refresh);
      setModels(data.models);
      setModelIdState((current) => {
        const byId = (id: string | null) => data.models.find((m) => m.id === id);
        const preferred = byId(data.default);
        // 默认模型可用时，一律跟随默认 —— 避免「设为默认」后右上角 chip 仍停在旧模型
        if (preferred?.status === "up") return preferred.id;
        // 默认不可用：手上这个还能用就留着，否则落到第一个可用的
        if (byId(current)?.status === "up") return current;
        const firstUp = data.models.find((m) => m.status === "up");
        return firstUp?.id || current || preferred?.id || data.models[0]?.id || "";
      });
    } catch (err) {
      setError(`模型清单加载失败：${(err as Error).message}`);
    }
  }, []);

  const reloadSessions = useCallback(async () => {
    try {
      const data = await fetchSessions();
      setSessions(data.sessions);
    } catch {
      /* 会话列表失败不影响聊天 */
    }
  }, []);

  useEffect(() => {
    void reloadModels();
    void reloadSessions();
  }, [reloadModels, reloadSessions]);

  // 模型状态会随隧道/Ollama/云服务连接变化（尤其服务器模型走 SSH 隧道，起停频繁），
  // 定期强制重新探测（refresh=true 跳过 10s 探活缓存），让「对话框模型切换面板」与「设置页」保持一致。
  useEffect(() => {
    const timer = setInterval(() => {
      void reloadModels(true);
    }, 15000);
    return () => clearInterval(timer);
  }, [reloadModels]);

  const setModelId = useCallback((id: string) => {
    setModelIdState(id);
    try {
      if (id) localStorage.setItem(MODEL_KEY, id);
    } catch {
      /* 隐私模式下只在本次生效 */
    }
  }, []);

  const newSession = useCallback(() => {
    abortRef.current?.abort();
    setSessionId(null);
    setMessages([]);
    setError(null);
    setApproval(null);
  }, []);

  const openSession = useCallback(async (id: string) => {
    abortRef.current?.abort();
    setError(null);
    setApproval(null);
    try {
      const data = await fetchMessages(id);
      setSessionId(id);
      setMessages(
        data.messages
          .filter((m) => m.role === "user" || m.role === "assistant")
          .map((m) => ({
            id: uid(),
            role: m.role as "user" | "assistant",
            content: m.content,
            reasoning: m.reasoning || undefined,
            trace: m.trace || undefined,
            plan: m.plan?.length ? m.plan : undefined,
          })),
      );
    } catch (err) {
      setError(`会话读取失败：${(err as Error).message}`);
    }
  }, []);

  const removeSession = useCallback(
    async (id: string) => {
      await deleteSession(id);
      if (sessionId === id) {
        setSessionId(null);
        setMessages([]);
      }
      void reloadSessions();
    },
    [reloadSessions, sessionId],
  );

  const stop = useCallback(() => {
    abortRef.current?.abort();
    if (runIdRef.current) void cancelRun(runIdRef.current);
  }, []);

  const patchLast = useCallback((patch: (m: Message) => Message) => {
    setMessages((prev) => {
      if (!prev.length) return prev;
      const next = prev.slice();
      next[next.length - 1] = patch(next[next.length - 1]);
      return next;
    });
  }, []);

  const send = useCallback(
    async (input: string) => {
      const text = input.trim();
      if (!text || streaming) return;

      setError(null);
      setMessages((prev) => [
        ...prev,
        { id: uid(), role: "user", content: text },
        { id: uid(), role: "assistant", content: "", reasoning: "" },
      ]);

      const controller = new AbortController();
      abortRef.current = controller;
      setStreaming(true);

      // 新会话：先建一个，保证刷新/切走还能回看
      let sid = sessionId;
      if (!sid) {
        try {
          const created = await createSession(text.slice(0, 40), modelId);
          sid = created.id;
          setSessionId(sid);
        } catch {
          /* 建会话失败不阻断对话 */
        }
      }

      try {
        for await (const ev of streamChat(
          {
            input: text,
            session_id: sid,
            model_id: modelId,
            // 权限随请求走：只读时后端连写工具的 schema 都不会下发
            permission: getPrefs().permission,
            // 设置页勾选的技能，由后端从 skills/*.md 读取并注入 system 上下文
            skills: getEnabledSkills(),
          },
          {
            signal: controller.signal,
            onSession: (id) => setSessionId(id),
          },
        )) {
          if (ev.type === "start") {
            runIdRef.current = ev.run_id;
          } else if (ev.type === "text") {
            patchLast((m) => ({ ...m, content: m.content + ev.text }));
          } else if (ev.type === "text_reset") {
            // 守卫触发重答：清掉刚流出的旧文本，避免一条消息里出现两版答案
            patchLast((m) => ({ ...m, content: "" }));
          } else if (ev.type === "reasoning") {
            patchLast((m) => ({ ...m, reasoning: (m.reasoning || "") + ev.text }));
          } else if (ev.type === "trace") {
            // 轨迹在 end 之前到达：每条回答各存一份
            patchLast((m) => ({ ...m, trace: ev.trace }));
          } else if (ev.type === "tool_call") {
            // 同一轮可能有多个调用，按到达顺序追加
            toolNames.current.set(ev.id, ev.name);
            patchLast((m) => ({
              ...m,
              tools: [...(m.tools || []), { id: ev.id, name: ev.name, args: ev.args }],
            }));
          } else if (ev.type === "tool_result") {
            if (toolNames.current.get(ev.id) === "run_shell" && ev.ok) {
              setFsVersion((v) => v + 1);          // 命令可能改了文件
            }
            patchLast((m) => {
              const tools = m.tools || [];
              const hit = tools.some((t) => t.id === ev.id);
              return {
                ...m,
                tools: hit
                  ? tools.map((t) => (t.id === ev.id ? { ...t, ok: ev.ok, result: ev.content } : t))
                  : [...tools, { id: ev.id, name: "tool", args: "", ok: ev.ok, result: ev.content }],
              };
            });
          } else if (ev.type === "approval") {
            setApproval({
              id: ev.id,
              call_id: ev.call_id,
              tool: ev.tool,
              path: ev.path,
              summary: ev.summary,
              added: ev.added,
              removed: ev.removed,
              created: ev.created,
              diff: ev.diff,
            });
          } else if (ev.type === "change") {
            patchLast((m) => ({
              ...m,
              changes: [
                ...(m.changes || []),
                {
                  id: ev.id,
                  path: ev.path,
                  tool: ev.tool,
                  added: ev.added,
                  removed: ev.removed,
                  created: ev.created,
                  call_id: ev.call_id,
                },
              ],
            }));
            setChangesVersion((v) => v + 1);
          } else if (ev.type === "plan") {
            // 清单是整份下发的：直接覆盖，同一轮多次更新以后到的为准
            patchLast((m) => ({ ...m, plan: ev.items }));
          } else if (ev.type === "usage") {
            patchLast((m) => ({
              ...m,
              usage: {
                prompt_tokens: ev.prompt_tokens,
                completion_tokens: ev.completion_tokens,
                ttft_ms: ev.ttft_ms,
              },
            }));
          } else if (ev.type === "end") {
            patchLast((m) => ({ ...m, finish: ev.reason, elapsed_ms: ev.elapsed_ms }));
          } else if (ev.type === "error") {
            patchLast((m) => ({ ...m, error: `${ev.message}${ev.hint ? ` · ${ev.hint}` : ""}` }));
            setError(`${ev.message}${ev.detail ? `：${ev.detail.slice(0, 200)}` : ""}`);
          }
        }
      } catch (err) {
        if ((err as Error).name !== "AbortError") {
          const detail = (err as Error).message;
          setError(`请求失败：${detail}`);
          patchLast((m) => ({ ...m, error: detail }));
        } else {
          patchLast((m) => ({ ...m, finish: "aborted" }));
        }
      } finally {
        setStreaming(false);
        abortRef.current = null;
        runIdRef.current = null;
        void reloadSessions();
      }
    },
    [modelId, patchLast, reloadSessions, sessionId, streaming],
  );

  const resolveApproval = useCallback(
    async (allow: boolean) => {
      const pending = approval;
      if (!pending) return;
      setApproval(null);
      try {
        await decideApproval(pending.id, allow);
      } catch (err) {
        setError(`审批没送出去：${(err as Error).message}`);
      }
    },
    [approval],
  );

  const dismissError = useCallback(() => setError(null), []);

  return {
    models,
    modelId,
    sessions,
    sessionId,
    messages,
    streaming,
    error,
    changesVersion,
    approval,
    resolveApproval,
    fsVersion,
    setModelId,
    send,
    stop,
    newSession,
    openSession,
    removeSession,
    reloadModels,
    dismissError,
  };
}
