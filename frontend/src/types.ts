export type ModelStatus = "up" | "down";

export interface ModelInfo {
  id: string;
  label: string;
  group: string;
  provider: string;
  kind: string;
  model: string;
  status: ModelStatus;
  latency_ms: number;
  context_window: number;
  context_window_configured: number;
  context_window_source: "probe" | "config";
  thinking: boolean;
  detail: string;
  available_models: string[];
}

export interface Session {
  id: string;
  title: string;
  model_id: string;
  created_at: number;
  updated_at: number;
  n?: number;
}

export interface Message {
  id: string;
  role: "user" | "assistant" | "system" | "tool";
  content: string;
  reasoning?: string;
  usage?: { prompt_tokens: number; completion_tokens: number; ttft_ms: number };
  elapsed_ms?: number;
  finish?: string;
  error?: string;
}

export type HarnessEvent =
  | { type: "start"; run_id: string; model_id: string; model: string }
  | { type: "text"; text: string }
  | { type: "reasoning"; text: string }
  | { type: "tool_call"; id: string; name: string; args: string }
  | { type: "tool_result"; id: string; ok: boolean; content: string }
  | { type: "usage"; prompt_tokens: number; completion_tokens: number; ttft_ms: number }
  | { type: "end"; reason: string; elapsed_ms: number }
  | { type: "error"; code: string; message: string; detail?: string; hint?: string };
