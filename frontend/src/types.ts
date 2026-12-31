export type ModelStatus = "up" | "down";

export type SessionFilter = "all" | "today" | "week";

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
  tools?: boolean;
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

/** 任务清单项状态：待办 / 进行中 / 已完成 */
export type PlanStatus = "pending" | "in_progress" | "completed";

export interface PlanItem {
  content: string;
  status: PlanStatus;
}

export interface ToolRun {
  id: string;
  name: string;
  args: string;
  ok?: boolean;
  result?: string;
}

/** 桌面壳通过 preload 暴露的动作；浏览器里为 undefined */
export interface DesktopBridge {
  isElectron: boolean;
  minimize: () => void;
  toggleMaximize: () => void;
  close: () => void;
  edit: (action: "undo" | "redo" | "cut" | "copy" | "paste" | "selectAll") => void;
  windowAction: (action: "minimize" | "maximize" | "fullscreen" | "devtools" | "close") => void;
  openDoc: (which: "readme" | "plan") => void;
  /** 弹系统原生「选择文件夹」框，取消返回 null（只有桌面壳有） */
  chooseDirectory?: (defaultPath?: string) => Promise<string | null>;
}

declare global {
  interface Window {
    desktop?: DesktopBridge;
  }
}

/** 一条回答的执行轨迹节点（对应后端 agent/trace.py 的 add 调用） */
export interface TraceNodeInfo {
  node: string;
  elapsed_ms?: number;
  input?: Record<string, unknown>;
  output?: Record<string, unknown>;
  [key: string]: unknown;
}

/** 整轮执行轨迹：SSE 的 trace 事件 / 历史消息里随回答一起落库 */
export interface TraceInfo {
  trace_id: string;
  run_id?: string;
  session_id?: string;
  created_at?: string;
  message?: string;
  model?: string;
  finish?: string;
  steps?: number;
  tool_calls?: number;
  elapsed_ms?: number;
  usage?: { prompt_tokens: number; completion_tokens: number; ttft_ms: number };
  nodes: TraceNodeInfo[];
}

export interface Message {
  id: string;
  role: "user" | "assistant" | "system" | "tool";
  content: string;
  reasoning?: string;
  tools?: ToolRun[];
  usage?: { prompt_tokens: number; completion_tokens: number; ttft_ms: number };
  elapsed_ms?: number;
  finish?: string;
  error?: string;
  /** 这一轮里模型改过的文件（跟 tool_call id 对应） */
  changes?: ChangeInfo[];
  /** 这一轮的执行轨迹（每段回答一个） */
  trace?: TraceInfo | null;
  /** 模型这一轮维护的任务清单（整份覆盖，空则不显示） */
  plan?: PlanItem[];
}

export type HarnessEvent =
  | { type: "start"; run_id: string; model_id: string; model: string }
  | { type: "text"; text: string }
  | { type: "text_reset"; reason: string }
  | { type: "reasoning"; text: string }
  | { type: "trace"; trace: TraceInfo }
  | { type: "tool_call"; id: string; name: string; args: string }
  | { type: "tool_result"; id: string; ok: boolean; content: string }
  | {
      type: "change";
      id: string;
      call_id: string;
      path: string;
      tool: string;
      added: number;
      removed: number;
      created: boolean;
    }
  | { type: "plan"; items: PlanItem[] }
  | { type: "usage"; prompt_tokens: number; completion_tokens: number; ttft_ms: number }
  | {
      type: "approval";
      id: string;
      call_id: string;
      tool: string;
      path: string;
      summary: string;
      added: number;
      removed: number;
      created: boolean;
      diff: string;
    }
  | { type: "end"; reason: string; elapsed_ms: number }
  | { type: "error"; code: string; message: string; detail?: string; hint?: string };

/** 工作区（文件管理的根） */
export interface WorkspaceInfo {
  root: string;
  name: string;
  exists: boolean;
  /** 最近切换过的工作区，新的在前；切换弹窗拿它做快捷入口 */
  recent?: string[];
  deny_dirs: string[];
  max_text_bytes: number;
}

export interface FsEntry {
  name: string;
  path: string;
  kind: "dir" | "file";
  size: number;
  mtime: number;
}

export interface FsTree {
  path: string;
  entries: FsEntry[];
  truncated: boolean;
  total: number;
}

export type FsFileKind = "text" | "image" | "binary" | "too_big";

export interface FsFile {
  path: string;
  name: string;
  size: number;
  mtime: number;
  kind: FsFileKind;
  language: string;
  content?: string;
  truncated?: boolean;
  lines?: number;
}

/** 一次写盘的摘要（SSE 的 change 事件 / /api/changes 的列表项） */
export interface ChangeInfo {
  id: string;
  path: string;
  tool: string;
  added: number;
  removed: number;
  created: boolean;
  created_at?: number;
  call_id?: string;
  run_id?: string;
  session_id?: string;
}

export interface ChangeDetail extends ChangeInfo {
  diff: string;
  before_bytes: number;
  after_bytes: number;
  truncated: boolean;
}

/** 挂起中的写盘确认（SSE 的 approval 事件） */
export interface ApprovalInfo {
  id: string;
  call_id: string;
  tool: string;
  path: string;
  summary: string;
  added: number;
  removed: number;
  created: boolean;
  diff: string;
}

/** 按文件聚合后的改动（同一文件多次改动压成一条，展开看时间线） */
export interface ChangeGroup {
  path: string;
  count: number;
  added: number;
  removed: number;
  created: boolean;
  last_at: number;
  changes: ChangeInfo[];
}
