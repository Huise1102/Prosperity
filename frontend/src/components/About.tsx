import type { ModelInfo } from "../types";

interface Props {
  open: boolean;
  onClose: () => void;
  model?: ModelInfo;
  isDesktop: boolean;
}

export function About({ open, onClose, model, isDesktop }: Props) {
  if (!open) return null;

  return (
    <div
      className="about-mask"
      onMouseDown={(e) => {
        if (e.target === e.currentTarget) onClose();
      }}
    >
      <div className="about" role="dialog" aria-modal="true" aria-label="关于">
        <div className="about-head">
          <img className="brand-mark" src="/brand.png" alt="" />
          <div>
            <div className="about-title">Prosperity Harness</div>
            <div className="about-sub">v0.1 · Agent Harness</div>
          </div>
        </div>

        <div className="about-rows">
          <div className="about-row">
            <span>形态</span>
            <span>{isDesktop ? "桌面端（Electron 壳 + 本机后端）" : "浏览器（同源托管）"}</span>
          </div>
          <div className="about-row">
            <span>当前模型</span>
            <span>{model ? `${model.label} · ${model.group}` : "未选择"}</span>
          </div>
          <div className="about-row">
            <span>后端</span>
            <span>
              {model ? `${model.kind} · ${model.status === "up" ? "可用" : "不可用"}` : "—"}
            </span>
          </div>
        </div>

        <div className="about-foot">
          <span>本地 Ollama / AutoDL vLLM / 云端 API 三栈可切换</span>
          <button className="btn-ghost tiny" onClick={onClose}>
            关闭
          </button>
        </div>
      </div>
    </div>
  );
}
