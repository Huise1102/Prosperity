import type {
  ChangeDetail,
  ChangeGroup,
  ChangeInfo,
  FsEntry,
  FsFile,
  FsTree,
  HarnessEvent,
  ModelInfo,
  PlanItem,
  Session,
  TraceInfo,
  WorkspaceInfo,
} from "../types";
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

// ── 模型配置 CRUD（设置页图形化增删改） ─────────────────────────

export interface ProviderCfg {
  id: string;
  label: string;
  kind: string;
  base_url: string;
  api_key_masked: string;
  has_key: boolean;
  start_command?: string;
  start_cwd?: string;
  models: ModelCfg[];
}

export interface ModelCfg {
  id: string;
  model: string;
  label: string;
  context_window: number;
  temperature: number;
  max_tokens: number;
  thinking: boolean;
  tools: boolean;
  max_steps: number;
  system_prompt?: string | null;
}

export interface ModelConfigView {
  default: string;
  buckets: {
    api: ProviderCfg[];
    local: ProviderCfg[];
    cloud: ProviderCfg[];
  };
}

export async function fetchModelConfig(): Promise<ModelConfigView> {
  return json("/api/modelcfg");
}

export interface ProviderInput {
  id: string;
  label: string;
  kind: string;
  base_url: string;
  api_key: string;
  timeout?: number | null;
  keep_alive?: string | null;
  start_command?: string;
  start_cwd?: string;
}

export async function upsertProvider(p: ProviderInput): Promise<{ ok: boolean }> {
  return json("/api/modelcfg/provider", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(p),
  });
}

export async function deleteProvider(id: string): Promise<{ ok: boolean }> {
  return json(`/api/modelcfg/provider/${encodeURIComponent(id)}`, { method: "DELETE" });
}

export interface ModelInput {
  id: string;
  model: string;
  label: string;
  context_window?: number;
  temperature?: number;
  max_tokens?: number;
  thinking?: boolean;
  tools?: boolean;
  max_steps?: number;
  system_prompt?: string | null;
}

export async function addModel(providerId: string, m: ModelInput): Promise<{ ok: boolean }> {
  return json(`/api/modelcfg/provider/${encodeURIComponent(providerId)}/model`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(m),
  });
}

export async function updateModel(
  providerId: string,
  modelId: string,
  patch: Partial<ModelInput>,
): Promise<{ ok: boolean }> {
  return json(
    `/api/modelcfg/provider/${encodeURIComponent(providerId)}/model?model_id=${encodeURIComponent(modelId)}`,
    {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(patch),
    },
  );
}

export async function deleteModel(providerId: string, modelId: string): Promise<{ ok: boolean }> {
  return json(
    `/api/modelcfg/provider/${encodeURIComponent(providerId)}/model?model_id=${encodeURIComponent(modelId)}`,
    {
      method: "DELETE",
    },
  );
}

export async function setDefaultModel(modelId: string): Promise<{ ok: boolean; default: string }> {
  return json("/api/modelcfg/default", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ model_id: modelId }),
  });
}

export async function resetModelConfig(): Promise<{ ok: boolean }> {
  return json("/api/modelcfg/reset", { method: "POST" });
}

export interface TestResult {
  ok: boolean;
  latency_ms: number;
  models: string[];
  detail: string;
  max_model_len: number | null;
}

export async function testProviderConnection(
  kind: string,
  base_url: string,
  api_key: string,
): Promise<TestResult> {
  return json("/api/modelcfg/test", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ kind, base_url, api_key }),
  });
}

export interface ProviderHealth {
  provider: string;
  label: string;
  kind: string;
  base_url: string;
  ok: boolean;
  latency_ms: number;
  models: string[];
  detail: string;
}

export async function fetchHealth(refresh = false): Promise<{ ok: boolean; providers: ProviderHealth[] }> {
  return json(`/api/health${refresh ? "?refresh=true" : ""}`);
}

export interface TunnelStatus {
  running: boolean;
  connected: boolean;
  pid: number | null;
  local_port: number;
  remote_port: number;
  ssh_host: string | null;
  ssh_port: string | null;
  started_at: number | null;
  last_error: string | null;
}

export async function fetchTunnelStatus(): Promise<TunnelStatus> {
  return json("/api/tunnel");
}

export async function startTunnel(): Promise<{ ok: boolean; running?: boolean; note?: string; error?: string }> {
  return json("/api/tunnel/start", { method: "POST" });
}

export async function stopTunnel(): Promise<{ ok: boolean }> {
  return json("/api/tunnel/stop", { method: "POST" });
}

export interface OllamaStatus {
  running: boolean;
  connected: boolean;
  pid: number | null;
  port: number;
  exe: string | null;
  started_at: number | null;
  last_error: string | null;
}

export async function fetchOllamaStatus(): Promise<OllamaStatus> {
  return json("/api/ollama");
}

export async function startOllama(): Promise<{ ok: boolean; running?: boolean; note?: string; error?: string }> {
  return json("/api/ollama/start", { method: "POST" });
}

export async function stopOllama(): Promise<{ ok: boolean }> {
  return json("/api/ollama/stop", { method: "POST" });
}

export interface LocalServiceStatus {
  provider: string;
  configured: boolean;
  running: boolean;
  connected: boolean;
  owned: boolean;
  pid: number | null;
  host: string;
  port: number;
  started_at: number | null;
  command: string;
  cwd: string;
  last_error: string | null;
  log: string;
}

export interface LocalServiceResult {
  ok: boolean;
  running?: boolean;
  connected?: boolean;
  pid?: number;
  note?: string;
  error?: string;
}

export async function fetchLocalService(providerId: string): Promise<LocalServiceStatus> {
  return json(`/api/localsvc/${encodeURIComponent(providerId)}`);
}

export async function startLocalService(providerId: string): Promise<LocalServiceResult> {
  return json(`/api/localsvc/${encodeURIComponent(providerId)}/start`, { method: "POST" });
}

export async function stopLocalService(providerId: string): Promise<LocalServiceResult> {
  return json(`/api/localsvc/${encodeURIComponent(providerId)}/stop`, { method: "POST" });
}

export interface ToolInfo {
  name: string;
  description: string;
}

export async function fetchTools(): Promise<{ tools: ToolInfo[] }> {
  return json("/api/tools");
}

export interface SkillInfo {
  id: string;
  name: string;
  description: string;
  body: string;
  chars: number;
  source: "builtin" | "user";
}

export async function fetchSkills(): Promise<{ skills: SkillInfo[]; dirs: string[]; max_chars: number }> {
  return json("/api/skills");
}

export interface SkillInput {
  id?: string;
  name: string;
  description: string;
  body: string;
}

export async function saveSkill(input: SkillInput): Promise<{ ok: boolean; skill: SkillInfo }> {
  return json("/api/skills", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(input),
  });
}

export async function deleteSkill(id: string): Promise<{ ok: boolean }> {
  return json(`/api/skills/${encodeURIComponent(id)}`, { method: "DELETE" });
}

// ── 用户偏好：data/harness.md，设置页直接编辑 ─────────────────────────

export interface PreferencesView {
  body: string;
  default: string;
  chars: number;
  is_default: boolean;
  path: string;
  max_chars: number;
  /** 工作区根的项目规则 AGENTS.md：只读展示，由用户自己在仓库里新建 */
  agents: { path: string; exists: boolean; chars: number; max_chars: number };
}

export async function fetchPreferences(): Promise<PreferencesView> {
  return json("/api/preferences");
}

export async function savePreferences(input: { body: string }): Promise<PreferencesView> {
  return json("/api/preferences", {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(input),
  });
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
): Promise<{
  session_id: string;
  messages: {
    role: string;
    content: string;
    reasoning: string;
    trace?: TraceInfo | null;
    /** 服务端从 SQLite 读出的任务清单，没有就是 null */
    plan?: PlanItem[] | null;
  }[];
}> {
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
  body: {
    input: string;
    session_id?: string | null;
    model_id?: string;
    permission?: "readonly" | "workspace" | "full";
    skills?: string[];
  },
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

// ── 工作区 / 文件 ─────────────────────────────

export async function fetchWorkspace(): Promise<WorkspaceInfo> {
  return json("/api/fs/info");
}

/** 切换工作区：换一个目录继续干活，工具与文件树都跟着换根 */
export async function switchWorkspace(path: string): Promise<WorkspaceInfo> {
  return json("/api/fs/workspace", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ path }),
  });
}

export async function fetchTree(path = "", showHidden = false): Promise<FsTree> {
  const qs = new URLSearchParams({ path });
  if (showHidden) qs.set("show_hidden", "true");
  return json(`/api/fs/tree?${qs.toString()}`);
}

export async function fetchFile(path: string): Promise<FsFile> {
  return json(`/api/fs/file?path=${encodeURIComponent(path)}`);
}

export async function searchFiles(q: string): Promise<{ query: string; results: FsEntry[]; truncated: boolean }> {
  return json(`/api/fs/search?q=${encodeURIComponent(q)}`);
}

/** 图片 / PDF 这类直接给 <img> / <iframe> 用的地址 */
export function rawUrl(path: string): string {
  return `${base()}/api/fs/raw?path=${encodeURIComponent(path)}`;
}

// ── 改动记录 ─────────────────────────────────

export async function fetchChanges(sessionId?: string | null, limit = 200): Promise<{ changes: ChangeInfo[] }> {
  const qs = new URLSearchParams({ limit: String(limit) });
  if (sessionId) qs.set("session_id", sessionId);
  return json(`/api/changes?${qs.toString()}`);
}

export async function fetchChange(id: string): Promise<ChangeDetail> {
  return json(`/api/changes/${encodeURIComponent(id)}`);
}

/** 给挂起的写盘确认一个结论 */
export async function decideApproval(id: string, allow: boolean): Promise<void> {
  await json(`/api/approvals/${encodeURIComponent(id)}`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ allow }),
  });
}

/** 把某次改动撤回去（磁盘内容必须仍是它写下的样子，否则后端会 409） */
export async function revertChange(id: string): Promise<{ ok: boolean; action: string; path: string }> {
  return json(`/api/changes/${encodeURIComponent(id)}/revert`, { method: "POST" });
}

export async function fetchChangeGroups(sessionId?: string | null, limit = 500): Promise<{ files: ChangeGroup[]; total: number }> {
  const qs = new URLSearchParams({ limit: String(limit) });
  if (sessionId) qs.set("session_id", sessionId);
  return json(`/api/changes/grouped?${qs.toString()}`);
}

/** 把一个文件在本会话里的所有改动整体回退到最早那份内容 */
export async function revertFile(sessionId: string, path: string): Promise<RevertResult> {
  const qs = new URLSearchParams({ session_id: sessionId, path });
  return json(`/api/changes/revert-file?${qs.toString()}`, { method: "POST" });
}

/** 本会话全部改动一次性回滚 */
export async function revertAll(sessionId: string): Promise<RevertResult> {
  const qs = new URLSearchParams({ session_id: sessionId });
  return json(`/api/changes/revert-all?${qs.toString()}`, { method: "POST" });
}

export interface RevertItem {
  path: string;
  ok: boolean;
  action?: "wrote" | "deleted";
  reason?: string;
}

export interface RevertResult {
  reverted: RevertItem[];
  skipped: RevertItem[];
  files: number;
}

// ── 终端 ─────────────────────────────────────

export interface ShellResult {
  ok: boolean;
  output: string;
  code: number;
  cwd: string;
  error: string;
}

export async function runShell(command: string, cwd = ""): Promise<ShellResult> {
  return json("/api/shell", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ command, cwd }),
  });
}

// ── 语音识别（阿里云 DashScope Paraformer/Fun-ASR） ─────────────

export interface AsrResult {
  ok: boolean;
  text: string;
  error: string;
}

export async function transcribeAudio(audioBase64: string, mime = "audio/wav"): Promise<AsrResult> {
  return json("/api/asr", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ audio: audioBase64, mime }),
  });
}

export async function asrStatus(): Promise<{
  local: boolean;
  local_model: string;
  cloud_configured: boolean;
  mode: "local" | "cloud" | "none";
}> {
  return json("/api/asr/status");
}
