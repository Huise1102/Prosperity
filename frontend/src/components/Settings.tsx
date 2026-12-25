import { useEffect, useState } from "react";
import type { ReactNode } from "react";
import { deleteSkill, fetchPreferences, fetchSkills, fetchTools, savePreferences, saveSkill } from "../api/client";
import type { PreferencesView, ProviderHealth, SkillInfo, ToolInfo } from "../api/client";
import { effectiveOrigin, getServerUrl, setServerUrl } from "../config";
import { DEFAULT_PREFS, getEnabledSkills, resetPrefs, setEnabledSkills as saveEnabledSkills, setPrefs, usePrefs } from "../settings";
import type { FontSize, Permission, SendMode, ThemeMode } from "../settings";
import { ModelSettings } from "./ModelSettings";

type Tab = "general" | "models" | "skills" | "prefs" | "plugins";

interface Props {
  open: boolean;
  initialTab?: Tab;
  onPickModel: (id: string) => void;
  streaming: boolean;
  onClose: () => void;
  onSaved: () => void;
}

const THEME_LABEL: Record<ThemeMode, string> = { dark: "深色", light: "浅色", system: "跟随系统" };
const PERMISSION_LABEL: Record<Permission, string> = {
  readonly: "只读",
  workspace: "工作区内修改",
  full: "完全访问",
};
const FONT_LABEL: Record<FontSize, string> = { small: "小", normal: "标准", large: "大" };

function Row({ title, desc, children }: { title: string; desc?: string; children: ReactNode }) {
  return (
    <div className="srow">
      <div className="srow-text">
        <div className="srow-title">{title}</div>
        {desc ? <div className="srow-desc">{desc}</div> : null}
      </div>
      <div className="srow-control">{children}</div>
    </div>
  );
}

function Switch({ checked, onChange }: { checked: boolean; onChange: (v: boolean) => void }) {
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

const TAB_ICONS: Record<Tab, ReactNode> = {
  general: (
    <svg viewBox="0 0 16 16" width="15" height="15" fill="none" stroke="currentColor" strokeWidth="1.4">
      <circle cx="8" cy="8" r="2.4" />
      <path
        d="M8 1.7v1.5M8 12.8v1.5M1.7 8h1.5M12.8 8h1.5M3.6 3.6l1 1M11.4 11.4l1 1M12.4 3.6l-1 1M4.6 11.4l-1 1"
        strokeLinecap="round"
      />
    </svg>
  ),
  models: (
    <svg viewBox="0 0 16 16" width="15" height="15" fill="none" stroke="currentColor" strokeWidth="1.4">
      <path d="M2 5.2 8 2l6 3.2-6 3.2-6-3.2Z" strokeLinejoin="round" />
      <path d="M2 8.6 8 11.8l6-3.2M2 11.6 8 14.8l6-3.2" strokeLinejoin="round" opacity="0.6" />
    </svg>
  ),
  plugins: (
    <svg viewBox="0 0 16 16" width="15" height="15" fill="none" stroke="currentColor" strokeWidth="1.4">
      <path d="M6 2v2.2M10 2v2.2" strokeLinecap="round" />
      <rect x="2.4" y="4.2" width="11.2" height="9.4" rx="2.2" />
      <path d="M6.4 8.4h3M6.4 10.8h4.2" strokeLinecap="round" opacity="0.65" />
    </svg>
  ),
  skills: (
    <svg viewBox="0 0 16 16" width="15" height="15" fill="none" stroke="currentColor" strokeWidth="1.4">
      <path d="M8 1.8 9.5 6l4.2 1.5-4.2 1.5L8 13.2 6.5 9 2.3 7.5 6.5 6 8 1.8Z" strokeLinejoin="round" />
    </svg>
  ),
  prefs: (
    <svg viewBox="0 0 16 16" width="15" height="15" fill="none" stroke="currentColor" strokeWidth="1.4">
      <path d="M2.6 2.8h4.1c.9 0 1.3.5 1.3 1.2v9.2c0-.7-.5-1.2-1.3-1.2H2.6Z" strokeLinejoin="round" />
      <path
        d="M13.4 2.8H9.3c-.9 0-1.3.5-1.3 1.2v9.2c0-.7.5-1.2 1.3-1.2h4.1Z"
        strokeLinejoin="round"
        opacity="0.7"
      />
    </svg>
  ),
};

const TABS: { key: Tab; label: string }[] = [
  { key: "general", label: "通用设置" },
  { key: "models", label: "模型" },
  { key: "skills", label: "技能" },
  { key: "prefs", label: "偏好" },
  { key: "plugins", label: "插件" },
];

// 三个「扩展能力」：是否启用由真实工具清单动态判定，不再手写死。
const PLUGIN_SLOTS: { name: string; desc: string; enabled: (names: string[]) => boolean }[] = [
  {
    name: "联网搜索",
    desc: "给模型 search + fetch 工具，联网检索并抓取网页正文。",
    enabled: (names) => names.includes("search") && names.includes("fetch"),
  },
  {
    name: "MCP 服务",
    desc: "把 MCP server 的工具映射进注册表，一处配置全线可用。",
    enabled: (names) => names.some((n) => n.startsWith("mcp__")),
  },
  {
    name: "文件写入",
    desc: "工作区内写文件；已接入权限确认与 diff 预览。",
    enabled: (names) => names.includes("write_file") || names.includes("edit_file"),
  },
];

export function Settings({
  open,
  initialTab,
  onPickModel,
  streaming,
  onClose,
  onSaved,
}: Props) {
  const prefs = usePrefs();
  const [tab, setTab] = useState<Tab>(initialTab || "general");
  const [pluginList, setPluginList] = useState<ToolInfo[] | null>(null);
  const [serverInput, setServerInput] = useState("");
  const [savedServer, setSavedServer] = useState("");
  const [testing, setTesting] = useState(false);
  const [testResult, setTestResult] = useState<{ ok: boolean; text: string } | null>(null);
  const [copied, setCopied] = useState(false);
  const [skillList, setSkillList] = useState<SkillInfo[] | null>(null);
  const [enabledSkills, setEnabledSkillsState] = useState<string[]>([]);
  const [openSkill, setOpenSkill] = useState<string | null>(null);
  const [skillForm, setSkillForm] = useState<{
    id: string;
    name: string;
    description: string;
    body: string;
  } | null>(null);
  const [skillSaving, setSkillSaving] = useState(false);
  const [skillError, setSkillError] = useState("");
  const [prefView, setPrefView] = useState<PreferencesView | null>(null);
  const [prefBody, setPrefBody] = useState<string | null>(null);
  const [prefSaving, setPrefSaving] = useState(false);
  const [prefError, setPrefError] = useState("");
  const [prefSaved, setPrefSaved] = useState(false);

  useEffect(() => {
    if (!open) return;
    setTab(initialTab || "general");
    setServerInput(getServerUrl());
    setSavedServer(getServerUrl());
    setTestResult(null);
    setEnabledSkillsState(getEnabledSkills());
    setOpenSkill(null);
    setSkillForm(null);
    setSkillError("");
    setPrefError("");
    setPrefSaved(false);
    setPrefBody(null);
    fetchPreferences()
      .then((d) => {
        setPrefView(d);
        setPrefBody(d.body);
      })
      .catch((err) => {
        setPrefView(null);
        setPrefError(`读取偏好失败：${(err as Error).message}`);
      });
    fetchTools()
      .then((d) => setPluginList(d.tools))
      .catch(() => setPluginList([]));
    fetchSkills()
      .then((d) => setSkillList(d.skills))
      .catch(() => setSkillList([]));
  }, [open, initialTab]);

  useEffect(() => {
    if (!open) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") onClose();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [open, onClose]);

  const testConnection = async () => {
    setTesting(true);
    setTestResult(null);
    const base = serverInput.trim().replace(/\/+$/, "");
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), 6000);
    try {
      const res = await fetch(`${base}/api/health`, { signal: controller.signal });
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const data = (await res.json()) as { providers: ProviderHealth[] };
      const up = data.providers.filter((p) => p.ok).length;
      setTestResult({ ok: true, text: `连上了 · ${data.providers.length} 个后端，${up} 个可用` });
    } catch (err) {
      setTestResult({
        ok: false,
        text: controller.signal.aborted ? "6 秒内没有响应，检查地址与防火墙" : (err as Error).message,
      });
    } finally {
      clearTimeout(timer);
      setTesting(false);
    }
  };

  const copyConfig = async () => {
    try {
      await navigator.clipboard.writeText("models.yaml");
      setCopied(true);
      setTimeout(() => setCopied(false), 1400);
    } catch {
      /* 忽略 */
    }
  };

  const toggleSkill = (id: string) => {
    setEnabledSkillsState((prev) => {
      const next = prev.includes(id) ? prev.filter((x) => x !== id) : [...prev, id];
      saveEnabledSkills(next);
      return next;
    });
  };

  const setAllSkills = (on: boolean) => {
    const next = on ? (skillList || []).map((s) => s.id) : [];
    setEnabledSkillsState(next);
    saveEnabledSkills(next);
  };

  const reloadSkills = async () => {
    try {
      const d = await fetchSkills();
      setSkillList(d.skills);
    } catch {
      setSkillList([]);
    }
  };

  const openNewSkill = () => {
    setSkillError("");
    setOpenSkill(null);
    setSkillForm({ id: "", name: "", description: "", body: "" });
  };

  const openEditSkill = (s: SkillInfo) => {
    setSkillError("");
    setOpenSkill(s.id);
    setSkillForm({ id: s.id, name: s.name, description: s.description, body: s.body });
  };

  const submitSkill = async () => {
    if (!skillForm || skillSaving) return;
    if (!skillForm.name.trim() || !skillForm.body.trim()) {
      setSkillError("名称和内容不能为空");
      return;
    }
    setSkillSaving(true);
    setSkillError("");
    try {
      await saveSkill({
        id: skillForm.id.trim() || undefined,
        name: skillForm.name.trim(),
        description: skillForm.description.trim(),
        body: skillForm.body,
      });
      setSkillForm(null);
      await reloadSkills();
    } catch (err) {
      setSkillError((err as Error).message);
    } finally {
      setSkillSaving(false);
    }
  };

  const removeSkill = async (s: SkillInfo) => {
    if (!window.confirm(`删除技能「${s.name}」？如果是覆盖内置技能的版本，删除后会恢复内置内容。`)) return;
    try {
      await deleteSkill(s.id);
      await reloadSkills();
      setSkillError("");
    } catch (err) {
      setSkillError((err as Error).message);
    }
  };

  const restorePref = () => {
    if (!prefView) return;
    setPrefBody(prefView.default);
    setPrefError("");
    setPrefSaved(false);
  };

  const submitPrefs = async () => {
    if (prefBody === null || prefSaving) return;
    const max = prefView?.max_chars ?? 12000;
    if (prefBody.length > max) {
      setPrefError(`偏好不能超过 ${max} 字符`);
      return;
    }
    setPrefSaving(true);
    setPrefError("");
    setPrefSaved(false);
    try {
      const d = await savePreferences({ body: prefBody });
      setPrefView(d);
      setPrefBody(d.body);
      setPrefSaved(true);
    } catch (err) {
      setPrefError((err as Error).message);
    } finally {
      setPrefSaving(false);
    }
  };

  if (!open) return null;

  return (
    <div
      className="settings-mask"
      onMouseDown={(e) => {
        if (e.target === e.currentTarget) onClose();
      }}
    >
      <div className="settings" role="dialog" aria-modal="true" aria-label="设置">
        <header className="settings-head">
          <h2>设置</h2>
          <div className="settings-head-actions">
            <span className="settings-origin" title="当前连接的服务地址">
              {effectiveOrigin() || "同源"}
            </span>
            <button className="btn-ghost tiny" onClick={() => void copyConfig()}>
              {copied ? "已复制路径" : "打开配置文件"}
            </button>
            <button className="btn-close" onClick={onClose} aria-label="关闭">
              ×
            </button>
          </div>
        </header>

        <div className="settings-body">
          <nav className="settings-nav">
            {TABS.map((t) => (
              <button
                key={t.key}
                className={`settings-tab${tab === t.key ? " active" : ""}`}
                onClick={() => setTab(t.key)}
              >
                {TAB_ICONS[t.key]}
                <span>{t.label}</span>
              </button>
            ))}
            <div className="settings-nav-foot">
              <span className="pill">v0.1</span>
              <span>Agent Harness</span>
            </div>
          </nav>

          <section className="settings-pane">
            {tab === "general" ? (
              <>
                <Row
                  title="权限"
                  desc={
                    prefs.permission === "readonly"
                      ? "只读：模型看不到写工具，读文件、算数照常"
                      : prefs.permission === "workspace"
                        ? "工作区内修改：每次写盘前弹确认，你点允许才落盘"
                        : "完全访问：不再确认，写完只留记录（可在右侧「改动」里撤销）"
                  }
                >
                  <select
                    className="sselect"
                    value={prefs.permission}
                    onChange={(e) => setPrefs({ permission: e.target.value as Permission })}
                  >
                    {(Object.keys(PERMISSION_LABEL) as Permission[]).map((k) => (
                      <option key={k} value={k}>
                        {PERMISSION_LABEL[k]}
                      </option>
                    ))}
                  </select>
                </Row>

                <Row title="语言" desc="界面语言">
                  <select className="sselect" value="zh" onChange={() => undefined}>
                    <option value="zh">中文</option>
                    <option value="en" disabled>
                      English（即将支持）
                    </option>
                  </select>
                </Row>

                <Row title="外观" desc="浅色主题会跟随系统配色切换">
                  <select
                    className="sselect"
                    value={prefs.theme}
                    onChange={(e) => setPrefs({ theme: e.target.value as ThemeMode })}
                  >
                    {(Object.keys(THEME_LABEL) as ThemeMode[]).map((k) => (
                      <option key={k} value={k}>
                        {THEME_LABEL[k]}
                      </option>
                    ))}
                  </select>
                </Row>

                <Row title="字号" desc="只影响对话正文，不改界面密度">
                  <div className="seg">
                    {(Object.keys(FONT_LABEL) as FontSize[]).map((k) => (
                      <button
                        key={k}
                        className={`seg-item${prefs.fontSize === k ? " active" : ""}`}
                        onClick={() => setPrefs({ fontSize: k })}
                      >
                        {FONT_LABEL[k]}
                      </button>
                    ))}
                  </div>
                </Row>

                <Row
                  title="发送方式"
                  desc={prefs.sendMode === "enter" ? "Enter 发送，Shift+Enter 换行" : "Ctrl/Cmd+Enter 发送，Enter 换行"}
                >
                  <select
                    className="sselect"
                    value={prefs.sendMode}
                    onChange={(e) => setPrefs({ sendMode: e.target.value as SendMode })}
                  >
                    <option value="enter">Enter 发送</option>
                    <option value="mod-enter">Ctrl/Cmd+Enter 发送</option>
                  </select>
                </Row>

                <Row title="显示思考过程" desc="关闭后仍会记录，只是不再展开思考块">
                  <Switch checked={prefs.showReasoning} onChange={(v) => setPrefs({ showReasoning: v })} />
                </Row>

                <div className="settings-note">
                  <span>偏好保存在本机浏览器，换设备不同步。</span>
                  <button
                    className="btn-ghost tiny"
                    onClick={() => {
                      resetPrefs();
                      setPrefs({ ...DEFAULT_PREFS });
                    }}
                  >
                    恢复默认
                  </button>
                </div>
              </>
            ) : null}

            {tab === "models" ? (
              <>
                <ModelSettings
                  onPickModel={onPickModel}
                  streaming={streaming}
                  onSaved={onSaved}
                />

                <div className="prov server-prov">
                  <div className="prov-head">
                    <span className={`dot ${savedServer ? "up" : "idle"}`} />
                    <span className="prov-label">本机连接地址</span>
                    <span className="tag">thin client</span>
                    <span className="prov-lat muted">{savedServer || "同源"}</span>
                  </div>
                  <div className="prov-detail">
                    手机或远程客户端填这台电脑的地址（如 http://192.168.0.106:8000）；桌面与浏览器留空即为同源。
                  </div>
                  <div className="server-row">
                    <input
                      value={serverInput}
                      placeholder="留空 = 同源"
                      onChange={(e) => {
                        setServerInput(e.target.value);
                        setTestResult(null);
                      }}
                      spellCheck={false}
                    />
                    <button className="btn-ghost tiny" disabled={testing} onClick={() => void testConnection()}>
                      {testing ? "测试中…" : "测试"}
                    </button>
                    <button
                      className="btn-primary tiny"
                      onClick={() => {
                        const value = serverInput.trim();
                        setServerUrl(value);
                        setSavedServer(value);
                        onSaved();
                      }}
                    >
                      保存
                    </button>
                  </div>
                  {testResult ? (
                    <div className={testResult.ok ? "test-ok" : "test-err"}>{testResult.text}</div>
                  ) : null}
                </div>
              </>
            ) : null}

            {tab === "skills" ? (
              <>
                <div className="skill-head">
                  <div className="bucket-head">
                    <span className="bucket-title">技能库</span>
                    <span className="bucket-note">
                      启用后只把名称和描述下发给模型，正文在相关时由模型自己加载
                    </span>
                  </div>
                  <button className="btn-primary tiny" onClick={openNewSkill}>
                    + 新建技能
                  </button>
                </div>

                {skillForm ? (
                  <div className="skill-form">
                    <div className="skill-form-grid">
                      <label>
                        名称
                        <input
                          value={skillForm.name}
                          maxLength={40}
                          placeholder="例如：周报整理"
                          onChange={(e) => setSkillForm({ ...skillForm, name: e.target.value })}
                        />
                      </label>
                      <label>
                        标识
                        <input
                          value={skillForm.id}
                          placeholder="留空自动生成"
                          spellCheck={false}
                          onChange={(e) => setSkillForm({ ...skillForm, id: e.target.value })}
                        />
                      </label>
                    </div>
                    <label>
                      描述
                      <input
                        value={skillForm.description}
                        maxLength={200}
                        placeholder="一句话说明什么时候使用这个技能"
                        onChange={(e) => setSkillForm({ ...skillForm, description: e.target.value })}
                      />
                    </label>
                    <label>
                      内容
                      <textarea
                        value={skillForm.body}
                        rows={10}
                        placeholder="写给模型的指令，支持 Markdown。"
                        onChange={(e) => setSkillForm({ ...skillForm, body: e.target.value })}
                      />
                    </label>
                    {skillError ? <div className="test-err">{skillError}</div> : null}
                    <div className="skill-form-actions">
                      <button className="btn-ghost tiny" onClick={() => setSkillForm(null)}>
                        取消
                      </button>
                      <button
                        className="btn-primary tiny"
                        disabled={skillSaving}
                        onClick={() => void submitSkill()}
                      >
                        {skillSaving ? "保存中…" : "保存技能"}
                      </button>
                    </div>
                  </div>
                ) : null}

                <div className="skill-toolbar">
                  <span>
                    已启用 {enabledSkills.length} / {skillList?.length ?? 0}
                  </span>
                  <div className="skill-toolbar-actions">
                    <button
                      className="btn-ghost tiny"
                      disabled={!skillList?.length}
                      onClick={() => setAllSkills(true)}
                    >
                      全部启用
                    </button>
                    <button
                      className="btn-ghost tiny"
                      disabled={!enabledSkills.length}
                      onClick={() => setAllSkills(false)}
                    >
                      全部停用
                    </button>
                  </div>
                </div>

                <div className="plugin-grid">
                  {(skillList || []).map((s) => {
                    const on = enabledSkills.includes(s.id);
                    const expanded = openSkill === s.id;
                    return (
                      <div className={`plugin skill${on ? "" : " off"}`} key={s.id}>
                        <div className="plugin-head">
                          <code className="plugin-name">{s.name}</code>
                          <Switch checked={on} onChange={() => toggleSkill(s.id)} />
                        </div>
                        <div className="plugin-desc">{s.description || "（暂无描述）"}</div>
                        <div className="skill-foot">
                          <div className="skill-foot-actions">
                            <button
                              className="btn-ghost tiny"
                              onClick={() => setOpenSkill(expanded ? null : s.id)}
                            >
                              {expanded ? "收起内容" : "查看内容"}
                            </button>
                            <button className="btn-ghost tiny" onClick={() => openEditSkill(s)}>
                              编辑
                            </button>
                            {s.source === "user" ? (
                              <button className="btn-ghost tiny" onClick={() => void removeSkill(s)}>
                                删除
                              </button>
                            ) : null}
                          </div>
                          <span className="skill-meta">
                            {s.source === "user" ? "用户" : "内置"} · {s.chars} 字符
                          </span>
                        </div>
                        {expanded ? <pre className="skill-body">{s.body}</pre> : null}
                      </div>
                    );
                  })}
                  {skillList === null ? <div className="plugin-desc muted">读取中…</div> : null}
                  {skillList?.length === 0 ? (
                    <div className="plugin-desc muted">
                      还没有技能：在 <code>skills/</code> 或 <code>data/skills/</code> 放一个 .md 文件即可。
                    </div>
                  ) : null}
                </div>

                <div className="settings-note">
                  <span>
                    勾选只是把这些技能放进菜单（id + 描述）；模型按任务相关性调用{" "}
                    <code>load_skill</code> 取正文。技能由图形界面保存到{" "}
                    <code>data/skills/</code>；标识与内置技能相同时会覆盖内置内容，
                    删除后恢复。模型不能改写技能。
                  </span>
                </div>
              </>
            ) : null}

            {tab === "prefs" ? (
              <>
                <div className="bucket-head">
                  <span className="bucket-title">偏好</span>
                  <span className="bucket-note">
                    你自己编写的长期约定，每轮对话注入，模型调用工具前也会读到
                  </span>
                </div>

                {prefView ? (
                  <div className="prefs-hint">
                    工作区根 <code>{prefView.agents.path}</code>：
                    {prefView.agents.exists
                      ? `已发现（${prefView.agents.chars} 字符），会先于下面的个人偏好注入`
                      : "未发现，可在仓库根自己新建一份项目规则"}
                  </div>
                ) : null}

                {prefBody === null ? (
                  <div className="plugin-desc muted">{prefError || "读取中…"}</div>
                ) : (
                  <>
                    <div className="prefs-block">
                      <div className="prefs-head">
                        <div>
                          <div className="srow-title">harness.md</div>
                          <div className="srow-desc">
                            写你的习惯与要求：沟通风格、做事方式、不要做什么
                          </div>
                        </div>
                        <button className="btn-ghost tiny" onClick={restorePref}>
                          恢复模板
                        </button>
                      </div>
                      <textarea
                        className="prefs-editor"
                        value={prefBody}
                        rows={16}
                        spellCheck={false}
                        placeholder="在这里写下希望模型长期遵守的约定…"
                        onChange={(e) => {
                          setPrefBody(e.target.value);
                          setPrefSaved(false);
                        }}
                      />
                      <div
                        className={`prefs-count${
                          prefView && prefBody.length > prefView.max_chars ? " over" : ""
                        }`}
                      >
                        {prefBody.length} / {prefView?.max_chars ?? 12000} 字符
                        {prefView ? ` · ${prefView.path}` : ""}
                      </div>
                    </div>

                    {prefError ? <div className="test-err">{prefError}</div> : null}
                    <div className="skill-form-actions">
                      {prefSaved ? <span className="test-ok">已保存，下一轮对话生效</span> : null}
                      <button
                        className="btn-primary tiny"
                        disabled={prefSaving}
                        onClick={() => void submitPrefs()}
                      >
                        {prefSaving ? "保存中…" : "保存偏好"}
                      </button>
                    </div>
                  </>
                )}

                <div className="settings-note">
                  <span>
                    注入顺序：AGENTS.md（项目规则）→ harness.md（个人偏好）→ 工具铁律；
                    留空则跳过。个人偏好保存在 <code>data/harness.md</code>（不进 git）。
                  </span>
                </div>
              </>
            ) : null}

            {tab === "plugins" ? (
              <>
                <div className="bucket-head">
                  <span className="bucket-title">内置工具</span>
                  <span className="bucket-note">
                    由后端 <code>agent/tools.py</code> 注册，模型可主动调用
                  </span>
                </div>

                <div className="plugin-grid">
                  {(pluginList || []).map((t) => (
                    <div className="plugin" key={t.name}>
                      <div className="plugin-head">
                        <code className="plugin-name">{t.name}</code>
                        <span className="tag ok">已启用</span>
                      </div>
                      <div className="plugin-desc">{t.description}</div>
                    </div>
                  ))}
                  {pluginList === null ? <div className="plugin-desc muted">读取中…</div> : null}
                  {pluginList?.length === 0 ? (
                    <div className="plugin-desc muted">没有读到工具清单（后端未启动？）</div>
                  ) : null}
                </div>

                <div className="bucket-head stacked">
                  <span className="bucket-title">扩展能力</span>
                  <span className="bucket-note">状态由后端实际注册的工具实时判定</span>
                </div>

                <div className="plugin-grid">
                  {PLUGIN_SLOTS.map((p) => {
                    const on = pluginList ? p.enabled(pluginList.map((t) => t.name)) : false;
                    return (
                      <div className={`plugin${on ? "" : " off"}`} key={p.name}>
                        <div className="plugin-head">
                          <code className="plugin-name">{p.name}</code>
                          <span className={`tag${on ? " ok" : ""}`}>{on ? "已启用" : "未启用"}</span>
                        </div>
                        <div className="plugin-desc">{p.desc}</div>
                      </div>
                    );
                  })}
                </div>
              </>
            ) : null}
          </section>
        </div>
      </div>
    </div>
  );
}
