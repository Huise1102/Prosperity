import { useState } from "react";
import { effectiveOrigin, getServerUrl, setServerUrl } from "../config";

interface Props {
  open: boolean;
  onClose: () => void;
  onSaved: () => void;
}

type TestState = { kind: "idle" } | { kind: "busy" } | { kind: "ok"; text: string } | { kind: "err"; text: string };

export function Settings({ open, onClose, onSaved }: Props) {
  const [value, setValue] = useState(getServerUrl());
  const [test, setTest] = useState<TestState>({ kind: "idle" });

  if (!open) return null;

  const target = value.trim() ? value.trim().replace(/\/+$/, "") : location.origin;

  const probe = async () => {
    setTest({ kind: "busy" });
    try {
      const res = await fetch(`${target}/api/health`);
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const data = (await res.json()) as { providers: { label: string; ok: boolean }[] };
      const up = data.providers.filter((p) => p.ok).length;
      setTest({ kind: "ok", text: `连通，${up}/${data.providers.length} 个后端可用` });
    } catch (err) {
      setTest({
        kind: "err",
        text: `连不上：${(err as Error).message}（检查地址、防火墙、后端是否用 serve-lan 启动）`,
      });
    }
  };

  return (
    <div className="modal-mask" onClick={onClose}>
      <div className="modal" onClick={(e) => e.stopPropagation()}>
        <div className="modal-head">
          <h3>连接设置</h3>
          <button className="btn-ghost tiny" onClick={onClose}>
            关闭
          </button>
        </div>

        <p className="modal-tip">
          浏览器/桌面版留空即同源；手机 App 里填电脑的局域网地址，例如
          <code> http://192.168.1.20:8000</code>
          （电脑上先运行 <code>scripts\serve-lan.ps1</code>）。
        </p>

        <label className="field">
          <span>服务器地址</span>
          <input
            value={value}
            placeholder={location.origin}
            onChange={(e) => {
              setValue(e.target.value);
              setTest({ kind: "idle" });
            }}
          />
        </label>

        <div className="modal-foot">
          <span className="muted">
            当前生效：<code>{effectiveOrigin() || "同源"}</code>
          </span>
          <div className="modal-actions">
            <button className="btn-ghost" onClick={() => void probe()} disabled={test.kind === "busy"}>
              {test.kind === "busy" ? "测试中…" : "测试连接"}
            </button>
            <button
              className="btn-send"
              onClick={() => {
                setServerUrl(value);
                onSaved();
                onClose();
              }}
            >
              保存
            </button>
          </div>
        </div>

        {test.kind === "ok" ? <div className="test-ok">{test.text}</div> : null}
        {test.kind === "err" ? <div className="test-err">{test.text}</div> : null}
      </div>
    </div>
  );
}
