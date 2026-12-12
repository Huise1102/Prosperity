import { useCallback, useEffect, useRef, useState } from "react";
import {
  cancelRun,
  createSession,
  deleteSession,
  fetchMessages,
  fetchModels,
  fetchSessions,
  streamChat,
} from "../api/client";
import type { Message, ModelInfo, Session } from "../types";

let seq = 0;
const uid = () => `m${++seq}-${Date.now().toString(36)}`;

export interface ChatState {
  models: ModelInfo[];
  modelId: string;
  sessions: Session[];
  sessionId: string | null;
  messages: Message[];
  streaming: boolean;
  error: string | null;
  setModelId: (id: string) => void;
  send: (input: string) => Promise<void>;
  stop: () => void;
  newSession: () => void;
  openSession: (id: string) => Promise<void>;
  removeSession: (id: string) => Promise<void>;
  reloadModels: () => Promise<void>;
  dismissError: () => void;
}

export function useChat(): ChatState {
  const [models, setModels] = useState<ModelInfo[]>([]);
  const [modelId, setModelIdState] = useState<string>("");
  const [sessions, setSessions] = useState<Session[]>([]);
  const [sessionId, setSessionId] = useState<string | null>(null);
  const [messages, setMessages] = useState<Message[]>([]);
  const [streaming, setStreaming] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const abortRef = useRef<AbortController | null>(null);
  const runIdRef = useRef<string | null>(null);

  const reloadModels = useCallback(async () => {
    try {
      const data = await fetchModels();
      setModels(data.models);
      setModelIdState((current) => {
        if (current && data.models.some((m) => m.id === current)) return current;
        // 默认模型不可用时，自动落到第一个可用的，避免一进来就报错
        const preferred = data.models.find((m) => m.id === data.default);
        if (preferred && preferred.status === "up") return preferred.id;
        const firstUp = data.models.find((m) => m.status === "up");
        return firstUp?.id || preferred?.id || data.models[0]?.id || "";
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

  const setModelId = useCallback((id: string) => setModelIdState(id), []);

  const newSession = useCallback(() => {
    abortRef.current?.abort();
    setSessionId(null);
    setMessages([]);
    setError(null);
  }, []);

  const openSession = useCallback(async (id: string) => {
    abortRef.current?.abort();
    setError(null);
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
          { input: text, session_id: sid, model_id: modelId },
          {
            signal: controller.signal,
            onSession: (id) => setSessionId(id),
          },
        )) {
          if (ev.type === "start") {
            runIdRef.current = ev.run_id;
          } else if (ev.type === "text") {
            patchLast((m) => ({ ...m, content: m.content + ev.text }));
          } else if (ev.type === "reasoning") {
            patchLast((m) => ({ ...m, reasoning: (m.reasoning || "") + ev.text }));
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

  const dismissError = useCallback(() => setError(null), []);

  return {
    models,
    modelId,
    sessions,
    sessionId,
    messages,
    streaming,
    error,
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
