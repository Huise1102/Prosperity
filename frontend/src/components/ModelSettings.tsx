import { useCallback, useEffect, useMemo, useState } from "react";
import type { ReactNode } from "react";
import {
  addModel,
  deleteModel,
  deleteProvider,
  fetchModelConfig,
  resetModelConfig,
  setDefaultModel,
  testProviderConnection,
  updateModel,
  upsertProvider,
} from "../api/client";
import { fetchTunnelStatus, startTunnel, stopTunnel } from "../api/client";
import { fetchOllamaStatus, startOllama, stopOllama } from "../api/client";
import { fetchLocalService, startLocalService, stopLocalService } from "../api/client";
import type {
  LocalServiceStatus,
  ModelCfg,
  ModelConfigView,
  OllamaStatus,
  ProviderCfg,
  TunnelStatus,
} from "../api/client";
import { fetchModels } from "../api/client";
import type { ModelInfo } from "../types";

type Bucket = "api" | "local" | "cloud";
type View = "home" | Bucket;

interface Props {
  onPickModel: (id: string) => void;
  streaming: boolean;
  onSaved: () => void;
}

const BUCKET_META: Record<Bucket, { title: string; sub: string; icon: ReactNode; desc: string }> = {
  api: {
    title: "云端 API",
    sub: "OpenAI 兼容接口",
    icon: (
      <svg viewBox="0 0 24 24" width="26" height="26" fill="none" stroke="currentColor" strokeWidth="1.5">
        <path d="M5 16.5a2.5 2.5 0 1 0 0-5 2.5 2.5 0 0 0 0 5Z" strokeLinejoin="round" />
        <path d="M19 7.5a2.5 2.5 0 1 0 0-5 2.5 2.5 0 0 0 0 5Z" strokeLinejoin="round" />
        <path d="M5 12h3l1.5-2 2 4 1.5-2H19" strokeLinecap="round" strokeLinejoin="round" />
      </svg>
    ),
    desc: "DeepSeek、OpenAI、Moonshot 等按 token 计费的云端模型",
  },
  local: {
    title: "本地模型",
    sub: "本机 Ollama / LM Studio",
    icon: (
      <svg viewBox="0 0 24 24" width="26" height="26" fill="none" stroke="currentColor" strokeWidth="1.5">
        <rect x="3" y="4" width="18" height="13" rx="2" />
        <path d="M8 21h8M12 17v4" strokeLinecap="round" />
        <path d="M7 9h4M7 12h7" strokeLinecap="round" opacity="0.7" />
      </svg>
    ),
    desc: "跑在本机的模型，数据不出本机，走 Ollama 原生协议",
  },
  cloud: {
    title: "服务器模型",
    sub: "自建 GPU / vLLM",
    icon: (
      <svg viewBox="0 0 24 24" width="26" height="26" fill="none" stroke="currentColor" strokeWidth="1.5">
        <rect x="4" y="4" width="16" height="6" rx="1.6" />
        <rect x="4" y="14" width="16" height="6" rx="1.6" />
        <path d="M8 7h.01M8 17h.01" strokeLinecap="round" strokeWidth="2.4" />
        <path d="M12 7h5M12 17h5" strokeLinecap="round" opacity="0.7" />
      </svg>
    ),
    desc: "AutoDL、自己的 GPU 服务器，经 vLLM 等自建部署",
  },
};

/** 探活发现配置的 model 名不在后端列表里 → 需要改名（如 deepseek-chat → deepseek-v4-pro） */
function isNameMismatch(m: ModelInfo | undefined): boolean {
  return !!m && m.status === "down" && m.available_models.length > 0 && /不在后端列表/.test(m.detail);
}

function Field({
  label,
  hint,
  children,
}: {
  label: string;
  hint?: string;
  children: ReactNode;
}) {
  return (
    <label className="cfg-field">
      <span className="cfg-label">{label}</span>
      {children}
      {hint ? <span className="cfg-hint">{hint}</span> : null}
    </label>
  );
}

function Toggle({ checked, onChange }: { checked: boolean; onChange: (v: boolean) => void }) {
  return (
    <button
      type="button"
      role="switch"
      aria-checked={checked}
      className={`switch${checked ? " on" : ""}`}
      onClick={() => onChange(!checked)}
    >
      <span />
    </button>
  );
}

export function ModelSettings({ onPickModel, streaming, onSaved }: Props) {
  const [view, setView] = useState<View>("home");
  const [config, setConfig] = useState<ModelConfigView | null>(null);
  const [models, setModels] = useState<ModelInfo[]>([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [toast, setToast] = useState<string | null>(null);

  const load = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      // config 优先（不依赖探活，秒回）；models 探活用缓存结果，避免某个后端不可达时长时间阻塞
      const cfg = await fetchModelConfig();
      setConfig(cfg);
      try {
        const m = await fetchModels(false);
        setModels(m.models);
      } catch {
        /* 探活失败不阻塞配置展示 */
      }
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  const notify = (msg: string) => {
    setToast(msg);
    window.setTimeout(() => setToast(null), 1800);
  };

  const withBusy = async (key: string, fn: () => Promise<void>) => {
    setBusy(key);
    setError(null);
    try {
      await fn();
      await load();
      onSaved();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(null);
    }
  };

  const defaultId = config?.default ?? "";
  const modelStatus = useMemo(() => {
    const map = new Map<string, ModelInfo>();
    for (const m of models) map.set(m.id, m);
    return map;
  }, [models]);

  const back = view !== "home" ? (
    <button className="btn-ghost tiny" onClick={() => setView("home")}>
      ← 返回
    </button>
  ) : null;

  return (
    <div className="modelset">
      {toast ? <div className="toast">{toast}</div> : null}

      {view === "home" ? (
        <HomeView
          config={config}
          loading={loading}
          error={error}
          defaultId={defaultId}
          status={modelStatus}
          onEnter={(b) => setView(b)}
          onReset={() => void withBusy("reset", async () => { await resetModelConfig(); notify("已还原到默认配置"); })}
          onRefresh={() => void load()}
        />
      ) : (
        <BucketView
          bucket={view}
          meta={BUCKET_META[view]}
          back={back}
          config={config}
          defaultId={defaultId}
          status={modelStatus}
          busy={busy}
          error={error}
          streaming={streaming}
          onPickModel={(id) => { onPickModel(id); void load(); onSaved(); }}
          onSaved={onSaved}
          onChanged={() => void load()}
          onNotify={notify}
          run={withBusy}
        />
      )}
    </div>
  );
}

// ── 主页面：三张接入方式卡片 ───────────────────────────────────────

function HomeView({
  config,
  loading,
  error,
  defaultId,
  status,
  onEnter,
  onReset,
  onRefresh,
}: {
  config: ModelConfigView | null;
  loading: boolean;
  error: string | null;
  defaultId: string;
  status: Map<string, ModelInfo>;
  onEnter: (b: Bucket) => void;
  onReset: () => void;
  onRefresh: () => void;
}) {
  const current = [...status.values()].find((m) => m.id === defaultId);

  const counts = useMemo(() => {
    if (!config) return { api: 0, local: 0, cloud: 0 };
    const c = (list: ProviderCfg[]) => list.reduce((n, p) => n + p.models.length, 0);
    return {
      api: c(config.buckets.api),
      local: c(config.buckets.local),
      cloud: c(config.buckets.cloud),
    };
  }, [config]);

  const upCount = (b: Bucket) => {
    if (!config) return 0;
    return config.buckets[b].reduce((n, p) => n + p.models.filter((m) => status.get(m.id)?.status === "up").length, 0);
  };

  const mismatches = (b: Bucket): ModelInfo[] => {
    if (!config) return [];
    const out: ModelInfo[] = [];
    for (const p of config.buckets[b]) {
      for (const m of p.models) {
        const info = status.get(m.id);
        if (isNameMismatch(info)) out.push(info!);
      }
    }
    return out;
  };

  return (
    <>
      <div className="models-toolbar">
        <div className="models-current">
          <span className="models-label">当前使用</span>
          {current ? (
            <>
              <span className={`dot ${current.status === "up" ? "up" : "down"}`} />
              <b>{current.label}</b>
              <span className="muted">{current.group}</span>
            </>
          ) : (
            <span className="muted">未选择</span>
          )}
        </div>
        <button className="btn-ghost tiny" disabled={loading} onClick={onRefresh}>
          {loading ? "刷新中…" : "重新探活"}
        </button>
      </div>

      {error ? <div className="inline-error">{error}</div> : null}

      <div className="access-grid">
        {(Object.keys(BUCKET_META) as Bucket[]).map((b) => {
          const meta = BUCKET_META[b];
          const total = counts[b];
          const up = upCount(b);
          const mm = mismatches(b);
          const hasDefault = config?.buckets[b].some((p) => p.models.some((m) => m.id === defaultId)) ?? false;
          return (
            <button key={b} className={`access-card${mm.length ? " warn" : ""}`} onClick={() => onEnter(b)}>
              <div className="access-icon">{meta.icon}</div>
              <div className="access-body">
                <div className="access-title">
                  {meta.title}
                  {hasDefault ? <span className="tag in-use">默认</span> : null}
                </div>
                <div className="access-sub">{meta.sub}</div>
                <div className="access-desc">{meta.desc}</div>
                <div className="access-meta">
                  <span className={`dot ${up > 0 ? "up" : mm.length ? "warn" : "idle"}`} />
                  {total} 个模型 · {up} 个可用
                </div>
                {mm.length ? (
                  <div className="access-warn">
                    <svg viewBox="0 0 16 16" width="13" height="13" fill="none" stroke="currentColor" strokeWidth="1.5">
                      <path d="M8 1.8 14.8 13.5H1.2L8 1.8Z" strokeLinejoin="round" />
                      <path d="M8 6.5v3M8 11.5h.01" strokeLinecap="round" />
                    </svg>
                    <span>模型名已失效：{mm.map((m) => m.model).join("、")}，点此修复</span>
                  </div>
                ) : null}
              </div>
              <svg className="access-arrow" viewBox="0 0 16 16" width="16" height="16" fill="none" stroke="currentColor" strokeWidth="1.5">
                <path d="M6 3.5 10.5 8 6 12.5" strokeLinecap="round" strokeLinejoin="round" />
              </svg>
            </button>
          );
        })}
      </div>

      <div className="settings-note">
        <span>
          三条线路自由切换：点进任意一条配置或切换默认模型，只影响之后发送的消息。
        </span>
        <button className="btn-ghost tiny" onClick={onReset}>
          还原默认配置
        </button>
      </div>
    </>
  );
}

// ── 子页面：某一接入方式下的 provider + model 管理 ────────────────

function BucketView({
  bucket,
  meta,
  back,
  config,
  defaultId,
  status,
  busy,
  error,
  streaming,
  onPickModel,
  onChanged,
  onNotify,
  run,
}: {
  bucket: Bucket;
  meta: (typeof BUCKET_META)[Bucket];
  back: ReactNode;
  config: ModelConfigView | null;
  defaultId: string;
  status: Map<string, ModelInfo>;
  busy: string | null;
  error: string | null;
  streaming: boolean;
  onPickModel: (id: string) => void;
  onSaved: () => void;
  onChanged: () => void;
  onNotify: (msg: string) => void;
  run: (key: string, fn: () => Promise<void>) => Promise<void>;
}) {
  const [editingProvider, setEditingProvider] = useState<ProviderCfg | null>(null);
  const [addingModelFor, setAddingModelFor] = useState<ProviderCfg | null>(null);
  const [editingModel, setEditingModel] = useState<{ provider: ProviderCfg; model: ModelCfg } | null>(null);

  const isCloud = bucket === "cloud";
  const isLocal = bucket === "local";
  const [tunnel, setTunnel] = useState<TunnelStatus | null>(null);
  const [tunnelBusy, setTunnelBusy] = useState(false);

  const [ollama, setOllama] = useState<OllamaStatus | null>(null);
  const [ollamaBusy, setOllamaBusy] = useState(false);

  // 本地模型服务（按 provider 配置的启动命令拉起）
  const [services, setServices] = useState<Record<string, LocalServiceStatus>>({});
  const [svcBusy, setSvcBusy] = useState<string | null>(null);

  const refreshTunnel = useCallback(async () => {
    if (!isCloud) return;
    try {
      setTunnel(await fetchTunnelStatus());
    } catch {
      setTunnel(null);
    }
  }, [isCloud]);

  useEffect(() => {
    if (!isCloud) return;
    void refreshTunnel();
    const timer = window.setInterval(() => void refreshTunnel(), 4000);
    return () => window.clearInterval(timer);
  }, [isCloud, refreshTunnel]);

  const onToggleTunnel = async () => {
    setTunnelBusy(true);
    try {
      if (tunnel?.running || tunnel?.connected) {
        await stopTunnel();
        onNotify("隧道已停止");
      } else {
        const r = await startTunnel();
        onNotify(r.error ? `启动失败：${r.error}` : r.note || "隧道已启动");
      }
      await refreshTunnel();
    } catch (e) {
      onNotify(`操作失败：${(e as Error).message}`);
    } finally {
      setTunnelBusy(false);
    }
  };

  const refreshOllama = useCallback(async () => {
    if (!isLocal) return;
    try {
      setOllama(await fetchOllamaStatus());
    } catch {
      setOllama(null);
    }
  }, [isLocal]);

  useEffect(() => {
    if (!isLocal) return;
    void refreshOllama();
    const timer = window.setInterval(() => void refreshOllama(), 4000);
    return () => window.clearInterval(timer);
  }, [isLocal, refreshOllama]);

  const onToggleOllama = async () => {
    setOllamaBusy(true);
    try {
      if (ollama?.running || ollama?.connected) {
        await stopOllama();
        onNotify("Ollama 已停止");
      } else {
        const r = await startOllama();
        onNotify(r.error ? `启动失败：${r.error}` : r.note || "Ollama 已启动");
      }
      await refreshOllama();
    } catch (e) {
      onNotify(`操作失败：${(e as Error).message}`);
    } finally {
      setOllamaBusy(false);
    }
  };

  const providers = config?.buckets[bucket] ?? [];

  const refreshServices = useCallback(async () => {
    const targets = (config?.buckets[bucket] ?? []).filter((p) => p.start_command);
    if (!targets.length) {
      setServices({});
      return;
    }
    const rows = await Promise.all(
      targets.map(async (p) => {
        try {
          return [p.id, await fetchLocalService(p.id)] as const;
        } catch {
          return null;
        }
      }),
    );
    const next: Record<string, LocalServiceStatus> = {};
    for (const row of rows) if (row) next[row[0]] = row[1];
    setServices(next);
  }, [config, bucket]);

  useEffect(() => {
    if (!(config?.buckets[bucket] ?? []).some((p) => p.start_command)) return;
    void refreshServices();
    const timer = window.setInterval(() => void refreshServices(), 4000);
    return () => window.clearInterval(timer);
  }, [config, bucket, refreshServices]);

  const onToggleService = async (p: ProviderCfg) => {
    const s = services[p.id];
    setSvcBusy(p.id);
    try {
      const stopping = Boolean(s?.running || s?.connected);
      const r = stopping ? await stopLocalService(p.id) : await startLocalService(p.id);
      if (!r.ok) onNotify(`操作失败：${r.error || "未知错误"}`);
      else onNotify(r.note || (stopping ? "服务已停止" : "服务已启动"));
      await refreshServices();
    } catch (e) {
      onNotify(`操作失败：${(e as Error).message}`);
    } finally {
      setSvcBusy(null);
    }
  };

  return (
    <>
      <div className="bucket-sub-head">
        <div className="bucket-sub-title">
          {meta.icon}
          <div>
            <b>{meta.title}</b>
            <span className="muted">{meta.sub}</span>
          </div>
        </div>
        {back}
      </div>

      {error ? <div className="inline-error">{error}</div> : null}

      {isCloud ? (
        <div className="tunnel-bar">
          <div className="tunnel-info">
            <span className={`dot ${tunnel?.connected ? "up" : tunnel?.running ? "warn" : "down"}`} />
            <div className="tunnel-text">
              <span className="tunnel-title">
                SSH 隧道
                {tunnel?.connected ? " · 已连通" : tunnel?.running ? " · 连接中…" : " · 未连接"}
              </span>
              <span className="tunnel-sub">
                {tunnel?.ssh_host
                  ? `${tunnel.ssh_host}:${tunnel.ssh_port} → 127.0.0.1:${tunnel.local_port}`
                  : "未配置 AUTODL_SSH_HOST / AUTODL_SSH_PORT"}
              </span>
              {tunnel?.last_error ? <span className="tunnel-err">{tunnel.last_error}</span> : null}
            </div>
          </div>
          <button
            className={`btn-ghost tiny${tunnel?.running || tunnel?.connected ? " danger" : ""}`}
            disabled={tunnelBusy}
            onClick={() => void onToggleTunnel()}
          >
            {tunnelBusy ? "处理中…" : tunnel?.running || tunnel?.connected ? "停止隧道" : "启动隧道"}
          </button>
        </div>
      ) : null}

      {isLocal ? (
        <div className="tunnel-bar">
          <div className="tunnel-info">
            <span className={`dot ${ollama?.connected ? "up" : ollama?.running ? "warn" : "down"}`} />
            <div className="tunnel-text">
              <span className="tunnel-title">
                Ollama 服务
                {ollama?.connected ? " · 已就绪" : ollama?.running ? " · 启动中…" : " · 未运行"}
              </span>
              <span className="tunnel-sub">
                {ollama?.exe
                  ? `${ollama.exe} → 127.0.0.1:${ollama.port}`
                  : "未找到 ollama 可执行文件"}
              </span>
              {ollama?.last_error ? <span className="tunnel-err">{ollama.last_error}</span> : null}
            </div>
          </div>
          <button
            className={`btn-ghost tiny${ollama?.running || ollama?.connected ? " danger" : ""}`}
            disabled={ollamaBusy}
            onClick={() => void onToggleOllama()}
          >
            {ollamaBusy ? "处理中…" : ollama?.running || ollama?.connected ? "停止服务" : "启动服务"}
          </button>
        </div>
      ) : null}

      {providers.length === 0 ? (
        <div className="settings-placeholder">
          还没有配置接入点，点右上角「添加接入点」。
        </div>
      ) : null}

      {providers.map((p) => (
        <div className="prov" key={p.id}>
          <div className="prov-head">
            <span className="prov-label">{p.label}</span>
            <span className="tag">{p.kind === "ollama-native" ? "Ollama 原生" : "OpenAI 兼容"}</span>
            <code className="prov-url">{p.base_url || "—"}</code>
            {p.has_key ? <span className="tag ok">已配 Key</span> : <span className="tag warn">未配 Key</span>}
            <span className="prov-actions">
              <button className="btn-ghost tiny" onClick={() => setEditingProvider(p)}>编辑</button>
              <button
                className="btn-ghost tiny danger"
                disabled={busy === `del-${p.id}`}
                onClick={() => {
                  if (window.confirm(`删除接入点「${p.label}」及其下所有模型？`)) {
                    void run(`del-${p.id}`, async () => { await deleteProvider(p.id); onNotify("已删除接入点"); });
                  }
                }}
              >
                删除
              </button>
            </span>
          </div>

          {p.start_command ? (
            <div className="tunnel-bar prov-svc">
              <div className="tunnel-info">
                <span
                  className={`dot ${
                    services[p.id]?.connected ? "up" : services[p.id]?.running ? "warn" : "down"
                  }`}
                />
                <div className="tunnel-text">
                  <span className="tunnel-title">
                    本地服务
                    {services[p.id]?.connected
                      ? " · 已就绪"
                      : services[p.id]?.running
                        ? " · 启动中…"
                        : " · 未运行"}
                  </span>
                  <span className="tunnel-sub">
                    {services[p.id]?.port
                      ? `${services[p.id].host}:${services[p.id].port}`
                      : p.base_url}
                    {services[p.id]?.pid ? ` · pid ${services[p.id].pid}` : ""}
                    {services[p.id]?.connected && !services[p.id]?.running ? " · 由外部启动" : ""}
                  </span>
                  {services[p.id]?.last_error ? (
                    <span className="tunnel-err">{services[p.id].last_error}</span>
                  ) : null}
                </div>
              </div>
              <button
                className={`btn-ghost tiny${services[p.id]?.running ? " danger" : ""}`}
                disabled={
                  svcBusy === p.id ||
                  Boolean(services[p.id]?.connected && !services[p.id]?.running)
                }
                onClick={() => void onToggleService(p)}
              >
                {svcBusy === p.id
                  ? "处理中…"
                  : services[p.id]?.running
                    ? "停止服务"
                    : services[p.id]?.connected
                      ? "外部运行中"
                      : "启动服务"}
              </button>
            </div>
          ) : null}

          <div className="prov-models">
            {p.models.map((m) => {
              const info = status.get(m.id);
              const inUse = m.id === defaultId;
              const up = info?.status === "up";
              const mismatch = isNameMismatch(info);
              return (
                <div key={m.id} className={`model-row${inUse ? " in-use" : ""}${mismatch ? " mismatch" : ""}`}>
                  <span className={`dot ${up ? "up" : mismatch ? "warn" : "down"}`} />
                  <div className="mr-main">
                    <span className="mr-label">{m.label}</span>
                    <code className="pm-name">{m.model}</code>
                    {mismatch ? (
                      <span className="pm-warn">
                        模型名已失效，实际可用：{info!.available_models.join("、")}
                      </span>
                    ) : null}
                  </div>
                  <span className="mr-meta">
                    {m.tools ? <span className="tag tools-on">工具</span> : null}
                    <span className="pm-meta">{m.context_window.toLocaleString()} tok</span>
                    {mismatch ? (
                      <button
                        className="btn-ghost tiny warn-btn"
                        disabled={busy === `fix-${m.id}`}
                        onClick={() => {
                          const fix = info!.available_models[0];
                          if (!fix) return;
                          void run(`fix-${m.id}`, async () => {
                            await updateModel(p.id, m.id, { model: fix, label: fix });
                            onNotify(`已改为 ${fix}`);
                          });
                        }}
                      >
                        改用 {info!.available_models[0]}
                      </button>
                    ) : inUse ? (
                      <span className="tag in-use">默认</span>
                    ) : (
                      <button
                        className="btn-ghost tiny"
                        disabled={!up || streaming || busy === `default-${m.id}`}
                        onClick={() =>
                          void run(`default-${m.id}`, async () => {
                            await setDefaultModel(m.id);
                            onPickModel(m.id);
                            onNotify("已切换默认模型");
                          })
                        }
                      >
                        设为默认
                      </button>
                    )}
                  </span>
                  <button
                    className="iconbtn edit"
                    title="编辑模型"
                    disabled={busy === `medit-${m.id}`}
                    onClick={() => setEditingModel({ provider: p, model: m })}
                  >
                    ✎
                  </button>
                  <button
                    className="iconbtn"
                    title="删除模型"
                    disabled={busy === `mdel-${m.id}`}
                    onClick={() => {
                      if (window.confirm(`删除模型「${m.label}」？`)) {
                        void run(`mdel-${m.id}`, async () => { await deleteModel(p.id, m.id); onNotify("已删除模型"); });
                      }
                    }}
                  >
                    ×
                  </button>
                </div>
              );
            })}

            <button
              className="model-add"
              onClick={() => setAddingModelFor(p)}
              disabled={busy !== null}
            >
              + 添加模型
            </button>
          </div>
        </div>
      ))}

      <button
        className="btn-ghost add-provider"
        onClick={() => setEditingProvider({ id: "", label: "", kind: "openai-compat", base_url: "", api_key_masked: "", has_key: false, models: [] })}
        disabled={busy !== null}
      >
        + 添加接入点
      </button>

      {editingProvider !== null ? (
        <ProviderEditor
          bucket={bucket}
          existing={editingProvider.id ? editingProvider : null}
          onClose={() => setEditingProvider(null)}
          onSaved={(msg) => { onNotify(msg); void onChanged(); setEditingProvider(null); }}
          run={run}
        />
      ) : null}

      {addingModelFor !== null ? (
        <ModelEditor
          provider={addingModelFor}
          onClose={() => setAddingModelFor(null)}
          onSaved={(msg) => { onNotify(msg); void onChanged(); setAddingModelFor(null); }}
          run={run}
        />
      ) : null}

      {editingModel !== null ? (
        <ModelEditor
          provider={editingModel.provider}
          existing={editingModel.model}
          onClose={() => setEditingModel(null)}
          onSaved={(msg) => { onNotify(msg); void onChanged(); setEditingModel(null); }}
          run={run}
        />
      ) : null}
    </>
  );
}

// ── 接入点编辑器 ───────────────────────────────────────────────────

function ProviderEditor({
  bucket,
  existing,
  onClose,
  onSaved,
  run,
}: {
  bucket: Bucket;
  existing: ProviderCfg | null;
  onClose: () => void;
  onSaved: (msg: string) => void;
  run: (key: string, fn: () => Promise<void>) => Promise<void>;
}) {
  const isNew = !existing;
  const defaultKind = bucket === "local" ? "ollama-native" : "openai-compat";
  const defaultUrl =
    bucket === "local"
      ? "http://127.0.0.1:11434"
      : bucket === "cloud"
        ? "http://127.0.0.1:18000/v1"
        : "https://api.deepseek.com/v1";

  const [id, setId] = useState(existing?.id ?? "");
  const [label, setLabel] = useState(existing?.label ?? "");
  const [kind, setKind] = useState(existing?.kind ?? defaultKind);
  const [url, setUrl] = useState(existing?.base_url ?? defaultUrl);
  const [key, setKey] = useState("");
  const [startCommand, setStartCommand] = useState(existing?.start_command ?? "");
  const [startCwd, setStartCwd] = useState(existing?.start_cwd ?? "");
  const [testing, setTesting] = useState(false);
  const [testRes, setTestRes] = useState<string | null>(null);

  const canSave = label.trim() && url.trim() && (isNew ? id.trim() : true);

  const test = async () => {
    setTesting(true);
    setTestRes(null);
    try {
      const r = await testProviderConnection(kind, url.trim(), key.trim());
      if (r.ok) {
        setTestRes(`✓ 连接成功 · ${r.latency_ms}ms · ${r.models.length} 个模型`);
      } else {
        setTestRes(`✗ ${r.detail || "连接失败"}`);
      }
    } catch (e) {
      setTestRes(`✗ ${(e as Error).message}`);
    } finally {
      setTesting(false);
    }
  };

  return (
    <div className="editor-mask" onMouseDown={(e) => e.target === e.currentTarget && onClose()}>
      <div className="editor" role="dialog">
        <header className="editor-head">
          <b>{isNew ? "添加接入点" : "编辑接入点"}</b>
          <button className="btn-close" onClick={onClose} aria-label="关闭">×</button>
        </header>
        <div className="editor-body">
          {isNew ? (
            <Field label="接入点 ID" hint="唯一标识，如 openai / my-server，创建后不可改">
              <input value={id} onChange={(e) => setId(e.target.value)} placeholder="openai" spellCheck={false} />
            </Field>
          ) : null}
          <Field label="显示名称">
            <input value={label} onChange={(e) => setLabel(e.target.value)} placeholder="OpenAI 官方" />
          </Field>
          <Field label="协议类型">
            <select value={kind} onChange={(e) => setKind(e.target.value)}>
              <option value="openai-compat">OpenAI 兼容（/v1/chat/completions）</option>
              <option value="ollama-native">Ollama 原生（/api/chat）</option>
            </select>
          </Field>
          <Field label="Base URL" hint="接口根地址，含 /v1（OpenAI 兼容时）">
            <input value={url} onChange={(e) => setUrl(e.target.value)} placeholder="https://api.openai.com/v1" spellCheck={false} />
          </Field>
          <Field label="API Key" hint={existing?.has_key ? `已保存 ${existing.api_key_masked}，留空保持不变` : "Ollama 原生可留空"}>
            <input
              type="password"
              value={key}
              onChange={(e) => setKey(e.target.value)}
              placeholder={existing?.has_key ? "••••••••（留空不修改）" : "sk-..."}
              spellCheck={false}
            />
          </Field>
          {kind !== "ollama-native" ? (
            <>
              <Field
                label="本地启动命令"
                hint="可选：填了之后接入点卡片出现「启动服务」按钮，例如 & 'D:\\models\\start.ps1'"
              >
                <input
                  value={startCommand}
                  onChange={(e) => setStartCommand(e.target.value)}
                  placeholder="& 'D:\\models\\start.ps1'"
                  spellCheck={false}
                />
              </Field>
              <Field label="启动工作目录" hint="命令在哪个目录执行；留空用项目根目录">
                <input
                  value={startCwd}
                  onChange={(e) => setStartCwd(e.target.value)}
                  placeholder="D:\\models"
                  spellCheck={false}
                />
              </Field>
            </>
          ) : null}
          <div className="editor-actions">
            <button className="btn-ghost tiny" disabled={testing} onClick={() => void test()}>
              {testing ? "测试中…" : "测试连接"}
            </button>
            <span className="flex1" />
            <button
              className="btn-primary tiny"
              disabled={!canSave}
              onClick={() =>
                void run(`save-provider`, async () => {
                  await upsertProvider({
                    id: isNew ? id.trim() : existing!.id,
                    label: label.trim(),
                    kind,
                    base_url: url.trim(),
                    api_key: key.trim() || (existing?.has_key ? "" : "EMPTY"),
                    start_command: startCommand.trim(),
                    start_cwd: startCwd.trim(),
                  });
                  onSaved(isNew ? "已添加接入点" : "已保存接入点");
                })
              }
            >
              保存
            </button>
          </div>
          {testRes ? <div className={testRes.startsWith("✓") ? "test-ok" : "test-err"}>{testRes}</div> : null}
        </div>
      </div>
    </div>
  );
}

// ── 模型编辑器 ─────────────────────────────────────────────────────

function ModelEditor({
  provider,
  existing,
  onClose,
  onSaved,
  run,
}: {
  provider: ProviderCfg;
  existing?: ModelCfg | null;
  onClose: () => void;
  onSaved: (msg: string) => void;
  run: (key: string, fn: () => Promise<void>) => Promise<void>;
}) {
  const isEdit = !!existing;
  const [id, setId] = useState(existing?.id ?? "");
  const [model, setModel] = useState(existing?.model ?? "");
  const [label, setLabel] = useState(existing?.label ?? "");
  const [ctx, setCtx] = useState(existing?.context_window ?? 8192);
  const [temp, setTemp] = useState(existing?.temperature ?? 0.7);
  const [maxTok, setMaxTok] = useState(existing?.max_tokens ?? 1024);
  const [tools, setTools] = useState(existing?.tools ?? true);
  const [thinking, setThinking] = useState(existing?.thinking ?? false);

  const canSave = model.trim() && label.trim() && (isEdit || id.trim());

  return (
    <div className="editor-mask" onMouseDown={(e) => e.target === e.currentTarget && onClose()}>
      <div className="editor" role="dialog">
        <header className="editor-head">
          <b>{isEdit ? "编辑模型" : "添加模型"} · {provider.label}</b>
          <button className="btn-close" onClick={onClose} aria-label="关闭">×</button>
        </header>
        <div className="editor-body">
          {isEdit ? (
            <Field label="模型 ID" hint="逻辑别名，创建后不可改">
              <input value={id} disabled spellCheck={false} />
            </Field>
          ) : (
            <Field label="模型 ID" hint="逻辑别名，如 gpt-4o / deepseek-chat，会拼成 provider/id">
              <input value={id} onChange={(e) => setId(e.target.value)} placeholder={provider.id ? `${provider.id}/gpt-4o` : "gpt-4o"} spellCheck={false} />
            </Field>
          )}
          <Field label="真实模型名" hint="调用后端时用的名字，如 gpt-4o、deepseek-r1:7b">
            <input value={model} onChange={(e) => setModel(e.target.value)} placeholder="gpt-4o" spellCheck={false} />
          </Field>
          <Field label="显示名称">
            <input value={label} onChange={(e) => setLabel(e.target.value)} placeholder="GPT-4o" />
          </Field>
          <div className="cfg-grid">
            <Field label="上下文窗口">
              <input type="number" value={ctx} onChange={(e) => setCtx(Number(e.target.value))} />
            </Field>
            <Field label="最大输出 token">
              <input type="number" value={maxTok} onChange={(e) => setMaxTok(Number(e.target.value))} />
            </Field>
            <Field label="温度">
              <input type="number" step="0.1" min="0" max="2" value={temp} onChange={(e) => setTemp(Number(e.target.value))} />
            </Field>
          </div>
          <div className="cfg-toggles">
            <label className="cfg-toggle">
              <span>工具调用（function calling）</span>
              <Toggle checked={tools} onChange={setTools} />
            </label>
            <label className="cfg-toggle">
              <span>思考模型（reasoning）</span>
              <Toggle checked={thinking} onChange={setThinking} />
            </label>
          </div>
          <div className="editor-actions">
            <span className="flex1" />
            <button
              className="btn-primary tiny"
              disabled={!canSave}
              onClick={() =>
                void run(`save-model`, async () => {
                  if (isEdit) {
                    await updateModel(provider.id, existing!.id, {
                      model: model.trim(),
                      label: label.trim(),
                      context_window: ctx,
                      temperature: temp,
                      max_tokens: maxTok,
                      tools,
                      thinking,
                    });
                    onSaved("已保存模型");
                  } else {
                    await addModel(provider.id, {
                      id: id.trim(),
                      model: model.trim(),
                      label: label.trim(),
                      context_window: ctx,
                      temperature: temp,
                      max_tokens: maxTok,
                      tools,
                      thinking,
                    });
                    onSaved("已添加模型");
                  }
                })
              }
            >
              {isEdit ? "保存" : "添加"}
            </button>
          </div>
        </div>
      </div>
    </div>
  );
}
