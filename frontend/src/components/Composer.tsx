import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { usePrefs, setPrefs } from "../settings";
import type { Permission } from "../settings";
import { fetchTree, searchFiles, transcribeAudio } from "../api/client";
import type { FsEntry } from "../types";
import type { Message, ModelInfo } from "../types";

interface Props {
  streaming: boolean;
  disabled?: boolean;
  model?: ModelInfo;
  models?: ModelInfo[];
  messages?: Message[];
  onSend: (text: string) => void;
  onStop: () => void;
  onOpenModels?: () => void;
  onPickModel?: (id: string) => void;
  /** 把「插入一段文本」的能力交给上层（预览面板点「引用」时用） */
  registerInsert?: (insert: ((text: string) => void) | null) => void;
}

const PERMISSION_LABEL: Record<Permission, string> = {
  readonly: "只读",
  workspace: "工作区内修改",
  full: "允许完全访问",
};

const PlusIcon = (
  <svg viewBox="0 0 16 16" width="15" height="15" fill="none" stroke="currentColor" strokeWidth="1.5" aria-hidden="true">
    <path d="M8 3.2v9.6M3.2 8h9.6" strokeLinecap="round" />
  </svg>
);

const SendIcon = (
  <svg viewBox="0 0 16 16" width="16" height="16" fill="none" aria-hidden="true">
    <path d="M8 13V3M8 3 4.5 6.5M8 3l3.5 3.5" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round" />
  </svg>
);

const StopIcon = (
  <svg viewBox="0 0 16 16" width="16" height="16" fill="currentColor" aria-hidden="true">
    <rect x="4.2" y="4.2" width="7.6" height="7.6" rx="1.4" />
  </svg>
);

const CaretIcon = (
  <svg viewBox="0 0 16 16" width="10" height="10" fill="none" stroke="currentColor" strokeWidth="1.5" aria-hidden="true">
    <path d="M4 6l4 4 4-4" strokeLinecap="round" strokeLinejoin="round" />
  </svg>
);

const MicIcon = (
  <svg viewBox="0 0 16 16" width="15" height="15" fill="none" stroke="currentColor" strokeWidth="1.4" aria-hidden="true">
    <rect x="6" y="2.4" width="4" height="7" rx="2" />
    <path d="M3.4 7.4a4.6 4.6 0 0 0 9.2 0M8 12v1.6" strokeLinecap="round" />
  </svg>
);

const ContextIcon = (
  <svg viewBox="0 0 16 16" width="15" height="15" fill="none" stroke="currentColor" strokeWidth="1.4" aria-hidden="true">
    <rect x="2.6" y="4.4" width="10.8" height="7.2" rx="1.6" />
    <path d="M5.4 4.4V2.8M10.6 4.4V2.8" strokeLinecap="round" />
  </svg>
);

/** 从输入文本里抽出已确认的 `@path` 引用：`@path` 后必须是空白或结尾才算完整引用 */
function parseMentions(text: string): string[] {
  const out: string[] = [];
  const re = /@([^\s@]+)(?=\s|$)/g;
  let m: RegExpExecArray | null;
  while ((m = re.exec(text)) !== null) {
    const p = m[1].replace(/[，。、；：,.;:]$/, "");
    if (p && !out.includes(p)) out.push(p);
  }
  return out;
}

function blobToBase64(blob: Blob): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => {
      const result = reader.result as string;
      // 去掉 data:audio/wav;base64, 前缀
      const comma = result.indexOf(",");
      resolve(comma >= 0 ? result.slice(comma + 1) : result);
    };
    reader.onerror = () => reject(reader.error);
    reader.readAsDataURL(blob);
  });
}

export function Composer({
  streaming,
  disabled,
  model,
  models,
  messages,
  onSend,
  onStop,
  onOpenModels,
  onPickModel,
  registerInsert,
}: Props) {
  const prefs = usePrefs();
  const [text, setText] = useState("");
  const ref = useRef<HTMLTextAreaElement | null>(null);
  const [permOpen, setPermOpen] = useState(false);
  const [pickerOpen, setPickerOpen] = useState(false);
  const [modelOpen, setModelOpen] = useState(false);
  const [dragOver, setDragOver] = useState(false);
  const [ctxOpen, setCtxOpen] = useState(false);
  const [voiceState, setVoiceState] = useState<"idle" | "recording" | "transcribing">("idle");
  const [voiceToast, setVoiceToast] = useState<string | null>(null);
  const permRef = useRef<HTMLDivElement | null>(null);
  const modelRef = useRef<HTMLDivElement | null>(null);
  const ctxRef = useRef<HTMLDivElement | null>(null);
  const mediaRecRef = useRef<MediaRecorder | null>(null);
  const mediaChunksRef = useRef<Blob[]>([]);
  const streamRef = useRef<MediaStream | null>(null);

  // ── @ 补全状态 ──
  const [mentionQuery, setMentionQuery] = useState<string | null>(null);
  const [mentionHits, setMentionHits] = useState<FsEntry[]>([]);
  const [mentionIdx, setMentionIdx] = useState(0);

  const mentions = useMemo(() => parseMentions(text), [text]);

  // 当前上下文占用：取最近一轮模型请求时实际发送的入参 token（含历史压缩后）
  const ctxUsed = useMemo(() => {
    for (let i = (messages?.length ?? 0) - 1; i >= 0; i--) {
      const m = messages?.[i];
      if (m?.usage?.prompt_tokens != null) return m.usage.prompt_tokens;
    }
    return 0;
  }, [messages]);

  const ctxCap = model?.context_window || 0;
  const ctxPct = ctxCap > 0 ? Math.min(100, Math.round((ctxUsed / ctxCap) * 100)) : 0;

  const MIN_H = 96;
  const MAX_H = 220;

  useEffect(() => {
    const el = ref.current;
    if (!el) return;
    // 自动增高：min-height 起步，超过最大高度才允许滚动
    el.style.height = "auto";
    const h = el.scrollHeight;
    if (h > MAX_H) {
      el.style.height = `${MAX_H}px`;
      el.classList.add("scrollable");
    } else {
      el.style.height = `${Math.max(MIN_H, h)}px`;
      el.classList.remove("scrollable");
    }
  }, [text]);

  const insert = useCallback((piece: string) => {
    setText((prev) => {
      if (!prev) return piece;
      const glue = /[\s@]$/.test(prev) ? "" : " ";
      return prev + glue + piece;
    });
    requestAnimationFrame(() => {
      const el = ref.current;
      if (!el) return;
      el.focus();
      el.setSelectionRange(el.value.length, el.value.length);
    });
  }, []);

  useEffect(() => {
    if (!registerInsert) return;
    registerInsert(insert);
    return () => registerInsert(null);
  }, [registerInsert, insert]);

  // ── 语音输入：MediaRecorder 录音 → 转 WAV → 上传 DashScope 识别 ──
  const showVoiceToast = (msg: string) => {
    setVoiceToast(msg);
    window.setTimeout(() => setVoiceToast(null), 3000);
  };

  const stopRecording = useCallback(() => {
    const rec = mediaRecRef.current;
    if (rec && rec.state !== "inactive") rec.stop();
    streamRef.current?.getTracks().forEach((t) => t.stop());
    streamRef.current = null;
    mediaRecRef.current = null;
  }, []);

  // 把录到的 webm/opus 转成 16k 单声道 WAV（DashScope 最稳的格式）
  const toWav = async (blob: Blob): Promise<Blob> => {
    const arrayBuf = await blob.arrayBuffer();
    const audioCtx = new AudioContext({ sampleRate: 16000 });
    const audioBuf = await audioCtx.decodeAudioData(arrayBuf);
    const ch0 = audioBuf.getChannelData(0);
    const pcm = new Int16Array(ch0.length);
    for (let i = 0; i < ch0.length; i++) {
      const s = Math.max(-1, Math.min(1, ch0[i]));
      pcm[i] = s < 0 ? s * 0x8000 : s * 0x7fff;
    }
    const wav = new ArrayBuffer(44 + pcm.length * 2);
    const v = new DataView(wav);
    const writeStr = (off: number, s: string) => {
      for (let i = 0; i < s.length; i++) v.setUint8(off + i, s.charCodeAt(i));
    };
    writeStr(0, "RIFF");
    v.setUint32(4, 36 + pcm.length * 2, true);
    writeStr(8, "WAVE");
    writeStr(12, "fmt ");
    v.setUint32(16, 16, true);
    v.setUint16(20, 1, true); // PCM
    v.setUint16(22, 1, true); // mono
    v.setUint32(24, 16000, true);
    v.setUint32(28, 32000, true); // byte rate
    v.setUint16(32, 2, true);
    v.setUint16(34, 16, true);
    writeStr(36, "data");
    v.setUint32(40, pcm.length * 2, true);
    for (let i = 0; i < pcm.length; i++) v.setInt16(44 + i * 2, pcm[i], true);
    void audioCtx.close();
    return new Blob([wav], { type: "audio/wav" });
  };

  const startRecording = async () => {
    if (!navigator.mediaDevices?.getUserMedia) {
      showVoiceToast("当前环境不支持录音（需要麦克风权限）");
      return;
    }
    if (voiceState === "recording") {
      stopRecording();
      return;
    }
    try {
      const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
      streamRef.current = stream;
      const rec = new MediaRecorder(stream);
      mediaChunksRef.current = [];
      rec.ondataavailable = (e) => {
        if (e.data.size > 0) mediaChunksRef.current.push(e.data);
      };
      rec.onstop = async () => {
        const blob = new Blob(mediaChunksRef.current, { type: rec.mimeType || "audio/webm" });
        mediaChunksRef.current = [];
        if (blob.size === 0) {
          setVoiceState("idle");
          return;
        }
        setVoiceState("transcribing");
        showVoiceToast("识别中…");
        try {
          const wav = await toWav(blob);
          const b64 = await blobToBase64(wav);
          const res = await transcribeAudio(b64, "audio/wav");
          if (res.ok && res.text) {
            insert(res.text);
            setVoiceToast(null);
          } else {
            showVoiceToast(res.error || "识别失败，请重试");
          }
        } catch (e) {
          showVoiceToast(`语音识别出错：${e instanceof Error ? e.message : String(e)}`);
        } finally {
          setVoiceState("idle");
        }
      };
      rec.start();
      mediaRecRef.current = rec;
      setVoiceState("recording");
    } catch (e) {
      showVoiceToast(`无法访问麦克风：${e instanceof Error ? e.message : String(e)}`);
    }
  };

  useEffect(() => stopRecording, [stopRecording]);

  // 点外部关闭下拉
  useEffect(() => {
    if (!permOpen && !modelOpen && !ctxOpen) return;
    const onDoc = (e: MouseEvent) => {
      if (permRef.current && !permRef.current.contains(e.target as Node)) setPermOpen(false);
      if (modelRef.current && !modelRef.current.contains(e.target as Node)) setModelOpen(false);
      if (ctxRef.current && !ctxRef.current.contains(e.target as Node)) setCtxOpen(false);
    };
    document.addEventListener("mousedown", onDoc);
    return () => document.removeEventListener("mousedown", onDoc);
  }, [permOpen, modelOpen, ctxOpen]);

  // ── @ 补全逻辑：光标前的 @xxx ──
  const updateMention = useCallback(() => {
    const el = ref.current;
    if (!el) return;
    const caret = el.selectionStart ?? 0;
    const before = text.slice(0, caret);
    const m = /@([^\s@]*)$/.exec(before);
    if (!m) {
      setMentionQuery(null);
      setMentionHits([]);
      return;
    }
    const q = m[1];
    setMentionQuery(q);
    setMentionIdx(0);
    if (q.length < 1) {
      // 空查询：列根目录一层
      fetchTree("")
        .then((t) => setMentionHits(t.entries ?? []))
        .catch(() => setMentionHits([]));
      return;
    }
    if (q.length < 2) return;
    searchFiles(q)
      .then((r) => setMentionHits(r.results))
      .catch(() => setMentionHits([]));
  }, [text]);

  const applyMention = useCallback(
    (entry: FsEntry) => {
      const el = ref.current;
      const caret = el?.selectionStart ?? text.length;
      const before = text.slice(0, caret);
      const after = text.slice(caret);
      const m = /@([^\s@]*)$/.exec(before);
      if (!m) return;
      const start = before.length - m[0].length;
      const next = before.slice(0, start) + "@" + entry.path + " " + after;
      setText(next);
      setMentionQuery(null);
      setMentionHits([]);
      requestAnimationFrame(() => {
        const pos = start + entry.path.length + 2;
        el?.focus();
        el?.setSelectionRange(pos, pos);
      });
    },
    [text],
  );

  const submit = () => {
    if (streaming || disabled) return;
    const value = text.trim();
    if (!value) return;
    onSend(value);
    setText("");
    setMentionQuery(null);
    setMentionHits([]);
  };

  const canSend = !disabled && text.trim().length > 0 && !streaming;

  // 删除一个已引用的附件（从文本里去掉 @path）
  const removeMention = (path: string) => {
    setText((prev) => {
      const re = new RegExp(`@${path.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")}\\s*`, "g");
      return prev.replace(re, "").replace(/\s{2,}/g, " ").trimEnd();
    });
  };

  // ── 拖拽文件进输入框 → @path 引用 ──
  const onDrop = (e: React.DragEvent) => {
    e.preventDefault();
    setDragOver(false);
    // 拖入的文件在本地磁盘，但工作区可能不同；这里取文件名做个提示式引用
    const files = Array.from(e.dataTransfer.files || []);
    const names = files.map((f) => f.name).join("、");
    if (names) {
      insert(`@${names}`);
    }
  };

  const upModels = useMemo(() => (models ?? []).filter((m) => m.status === "up"), [models]);

  // 按接入方式分类：api→云端API，local→本地模型，cloud→服务器
  const MODEL_CATEGORIES = useMemo(
    () => [
      { key: "api", title: "云端 API" },
      { key: "local", title: "本地模型" },
      { key: "cloud", title: "服务器" },
    ],
    []
  );
  const groupedModels = useMemo(() => {
    const out: { title: string; items: typeof upModels }[] = [];
    for (const cat of MODEL_CATEGORIES) {
      const items = upModels.filter((m) => m.id.startsWith(cat.key + "/"));
      if (items.length > 0) out.push({ title: cat.title, items });
    }
    // 兜底：不属于任何已知前缀的模型归入「其他」
    const known = new Set(MODEL_CATEGORIES.map((c) => c.key + "/"));
    const others = upModels.filter((m) => ![...known].some((p) => m.id.startsWith(p)));
    if (others.length > 0) out.push({ title: "其他", items: others });
    return out;
  }, [upModels, MODEL_CATEGORIES]);

  return (
    <div className="composer">
      <div
        className={`composer-card${dragOver ? " dragover" : ""}`}
        onDragOver={(e) => { e.preventDefault(); setDragOver(true); }}
        onDragLeave={() => setDragOver(false)}
        onDrop={onDrop}
      >
        {/* 附件胶囊栏 */}
        {mentions.length > 0 ? (
          <div className="attach-bar">
            {mentions.map((p) => (
              <span className="attach-chip" key={p}>
                <svg viewBox="0 0 16 16" width="12" height="12" fill="none" stroke="currentColor" strokeWidth="1.5" aria-hidden="true">
                  <path d="M9.5 3.2 5 7.7a1.8 1.8 0 0 0 2.5 2.5l4-4a3 3 0 0 0-4.2-4.2l-4 4a4.2 4.2 0 0 0 5.9 5.9" strokeLinecap="round" />
                </svg>
                <span className="attach-name">{p}</span>
                <button className="attach-x" onClick={() => removeMention(p)} title="移除引用" aria-label="移除引用">×</button>
              </span>
            ))}
          </div>
        ) : null}

        <textarea
          ref={ref}
          value={text}
          rows={1}
          placeholder={
            prefs.sendMode === "enter"
              ? "输入问题，@ 可引用文件；Enter 发送 / Shift+Enter 换行"
              : "输入问题，@ 可引用文件；Ctrl+Enter 发送 / Enter 换行"
          }
          onChange={(e) => setText(e.target.value)}
          onSelect={updateMention}
          onKeyUp={updateMention}
          onClick={updateMention}
          onKeyDown={(e) => {
            // @ 补全时的键盘导航优先
            if (mentionQuery !== null && mentionHits.length > 0) {
              if (e.key === "ArrowDown") {
                e.preventDefault();
                setMentionIdx((i) => (i + 1) % mentionHits.length);
                return;
              }
              if (e.key === "ArrowUp") {
                e.preventDefault();
                setMentionIdx((i) => (i - 1 + mentionHits.length) % mentionHits.length);
                return;
              }
              if (e.key === "Enter" || e.key === "Tab") {
                e.preventDefault();
                applyMention(mentionHits[mentionIdx]);
                return;
              }
              if (e.key === "Escape") {
                e.preventDefault();
                setMentionQuery(null);
                setMentionHits([]);
                return;
              }
            }
            if (e.key !== "Enter" || e.nativeEvent.isComposing) return;
            const shouldSend =
              prefs.sendMode === "enter" ? !e.shiftKey : e.ctrlKey || e.metaKey;
            if (!shouldSend) return;
            e.preventDefault();
            submit();
          }}
        />

        {/* @ 补全候选 */}
        {mentionQuery !== null && mentionHits.length > 0 ? (
          <div className="mention-pop">
            {mentionHits.map((h, i) => (
              <button
                key={h.path}
                className={`mention-item${i === mentionIdx ? " on" : ""}`}
                onMouseDown={(e) => { e.preventDefault(); applyMention(h); }}
                onMouseEnter={() => setMentionIdx(i)}
              >
                <span className="fp-ic">{h.kind === "dir" ? "📁" : "📄"}</span>
                <span className="mention-path">{h.path}</span>
              </button>
            ))}
          </div>
        ) : null}

        <div className="composer-bar">
          <div className="composer-bar-left">
            <button
              className="composer-iconbtn"
              title="引用文件"
              aria-label="引用文件"
              onClick={() => setPickerOpen(true)}
            >
              {PlusIcon}
            </button>

            {/* 权限下拉 */}
            <div className="perm-wrap" ref={permRef}>
              <button
                className={`perm-chip${prefs.permission === "full" ? " danger" : ""}`}
                title="权限"
                onClick={() => setPermOpen((v) => !v)}
              >
                {prefs.permission === "full" ? (
                  <svg viewBox="0 0 16 16" width="12" height="12" fill="none" stroke="currentColor" strokeWidth="1.5" aria-hidden="true">
                    <circle cx="8" cy="8" r="6" />
                    <path d="M8 4.6v3.6M8 10.8h.01" strokeLinecap="round" />
                  </svg>
                ) : null}
                <span>{PERMISSION_LABEL[prefs.permission]}</span>
                {CaretIcon}
              </button>
              {permOpen ? (
                <div className="perm-menu">
                  {(Object.keys(PERMISSION_LABEL) as Permission[]).map((k) => (
                    <button
                      key={k}
                      className={`perm-item${k === "full" ? " danger" : ""}${prefs.permission === k ? " on" : ""}`}
                      onClick={() => {
                        setPrefs({ permission: k });
                        setPermOpen(false);
                      }}
                    >
                      <span>{PERMISSION_LABEL[k]}</span>
                      {prefs.permission === k ? <span className="perm-check">✓</span> : null}
                    </button>
                  ))}
                </div>
              ) : null}
            </div>
          </div>

          <div className="composer-bar-right">
            {model ? (
              <div className="perm-wrap" ref={modelRef}>
                <button
                  className="composer-model"
                  title="切换模型"
                  disabled={streaming}
                  onClick={() => setModelOpen((v) => !v)}
                >
                  <span className={`dot ${model.status === "up" ? "up" : "down"}`} />
                  <span>{model.label}</span>
                  {CaretIcon}
                </button>
                {modelOpen ? (
                  <div className="model-menu">
                    {upModels.length === 0 ? (
                      <div className="model-empty">没有可用模型</div>
                    ) : (
                      groupedModels.map((grp) => (
                        <div className="model-group" key={grp.title}>
                          <div className="model-group-title">{grp.title}</div>
                          {grp.items.map((m) => (
                            <button
                              key={m.id}
                              className={`model-item${m.id === model.id ? " on" : ""}`}
                              onClick={() => {
                                onPickModel?.(m.id);
                                setModelOpen(false);
                              }}
                            >
                              <span className={`dot ${m.status === "up" ? "up" : "down"}`} />
                              <span className="model-item-label">{m.label}</span>
                              {m.id === model.id ? <span className="perm-check">✓</span> : null}
                            </button>
                          ))}
                        </div>
                      ))
                    )}
                    <button className="model-manage" onClick={() => { setModelOpen(false); onOpenModels?.(); }}>
                      管理模型…
                    </button>
                  </div>
                ) : null}
              </div>
            ) : null}

            {/* 语音输入（阿里云 DashScope Paraformer/Fun-ASR） */}
            <button
              className={`composer-iconbtn${voiceState === "recording" ? " recording" : ""}`}
              title={voiceState === "recording" ? "停止录音" : voiceState === "transcribing" ? "识别中…" : "语音输入"}
              aria-label={voiceState === "recording" ? "停止录音" : "语音输入"}
              onClick={() => void startRecording()}
            >
              {MicIcon}
            </button>

            {/* 上下文窗口 */}
            <div className="perm-wrap" ref={ctxRef}>
              <button
                className="composer-iconbtn"
                title="上下文窗口"
                aria-label="上下文窗口"
                onClick={() => setCtxOpen((v) => !v)}
              >
                {ContextIcon}
              </button>
              {ctxOpen ? (
                <div className="ctx-menu">
                  <div className="ctx-head">上下文窗口</div>
                  <div className="ctx-row">
                    <span className="ctx-label">当前模型</span>
                    <span className="ctx-val">{model?.label ?? "—"}</span>
                  </div>
                  <div className="ctx-row">
                    <span className="ctx-label">当前占用</span>
                    <span className="ctx-val">
                      {ctxUsed > 0 ? `${ctxUsed.toLocaleString()} tokens` : "—"}
                    </span>
                  </div>
                  <div className="ctx-row">
                    <span className="ctx-label">上下文上限</span>
                    <span className="ctx-val">
                      {model ? `${(model.context_window || 0).toLocaleString()} tokens` : "—"}
                    </span>
                  </div>
                  {ctxCap > 0 ? (
                    <div className="ctx-bar">
                      <div className="ctx-bar-fill" style={{ width: `${ctxPct}%` }} />
                    </div>
                  ) : null}
                  <div className="ctx-note">
                    {ctxUsed > 0
                      ? `已占用 ${ctxPct}%。达到上限后，较早的消息会自动压缩或截断。`
                      : "发送一条消息后即可看到当前上下文占用情况。"}
                  </div>
                </div>
              ) : null}
            </div>

            {streaming ? (
              <button className="composer-send stop" onClick={onStop} title="停止生成" aria-label="停止生成">
                {StopIcon}
              </button>
            ) : (
              <button
                className="composer-send"
                onClick={submit}
                disabled={!canSend}
                title="发送"
                aria-label="发送"
              >
                {SendIcon}
              </button>
            )}
          </div>
        </div>
      </div>

      {voiceToast ? <div className="voice-toast">{voiceToast}</div> : null}

      {pickerOpen ? (
        <FilePicker onClose={() => setPickerOpen(false)} onPick={(p) => { insert(`@${p}`); setPickerOpen(false); }} />
      ) : null}
    </div>
  );
}

// ── 工作区文件选择弹层（「+」按钮用） ───────────────────────────

function FilePicker({ onClose, onPick }: { onClose: () => void; onPick: (path: string) => void }) {
  const [path, setPath] = useState("");
  const [entries, setEntries] = useState<FsEntry[] | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async (p: string) => {
    setLoading(true);
    setError(null);
    try {
      const tree = await fetchTree(p);
      setEntries(tree.entries ?? []);
      setPath(p);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void load("");
  }, [load]);

  return (
    <div className="editor-mask" onMouseDown={(e) => e.target === e.currentTarget && onClose()}>
      <div className="filepicker" role="dialog">
        <header className="editor-head">
          <b>引用文件</b>
          <button className="btn-close" onClick={onClose} aria-label="关闭">×</button>
        </header>
        <div className="filepicker-body">
          {path ? (
            <button className="fp-up" onClick={() => { const parts = path.split("/"); parts.pop(); void load(parts.join("/")); }}>
              ← 上级目录
            </button>
          ) : null}
          {loading ? (
            <div className="fp-empty">加载中…</div>
          ) : error ? (
            <div className="fp-empty">{error}</div>
          ) : entries && entries.length === 0 ? (
            <div className="fp-empty">（空目录）</div>
          ) : (
            <ul className="fp-list">
              {entries!.map((e) => (
                <li key={e.path}>
                  {e.kind === "dir" ? (
                    <button className="fp-row" onClick={() => void load(e.path)}>
                      <span className="fp-ic">📁</span>
                      <span className="fp-name">{e.name}</span>
                      <span className="fp-arrow">›</span>
                    </button>
                  ) : (
                    <button className="fp-row" onClick={() => onPick(e.path)}>
                      <span className="fp-ic">📄</span>
                      <span className="fp-name">{e.name}</span>
                      <span className="fp-size">{e.size ? `${e.size} B` : ""}</span>
                    </button>
                  )}
                </li>
              ))}
            </ul>
          )}
        </div>
      </div>
    </div>
  );
}
