import type { ModelInfo } from "../types";

interface Props {
  models: ModelInfo[];
  value: string;
  onChange: (id: string) => void;
  onRefresh: () => void;
  disabled?: boolean;
}

export function ModelPicker({ models, value, onChange, onRefresh, disabled }: Props) {
  const groups = new Map<string, ModelInfo[]>();
  for (const m of models) {
    const list = groups.get(m.group) || [];
    list.push(m);
    groups.set(m.group, list);
  }
  const current = models.find((m) => m.id === value);

  return (
    <div className="picker">
      <div className="picker-row">
        <span className={`dot ${current?.status === "up" ? "up" : current ? "down" : "idle"}`} />
        <select
          className="picker-select"
          value={value}
          disabled={disabled}
          onChange={(e) => onChange(e.target.value)}
        >
          {[...groups.entries()].map(([group, list]) => (
            <optgroup key={group} label={group}>
              {list.map((m) => (
                <option key={m.id} value={m.id}>
                  {m.label}
                  {m.status === "down" ? "（不可用）" : ""}
                </option>
              ))}
            </optgroup>
          ))}
        </select>
        <button className="btn-ghost" onClick={onRefresh} title="重新探活">
          探活
        </button>
      </div>
      <div className="picker-meta">
        {current ? (
          <>
            <span className={`tag ${current.kind}`}>{current.kind}</span>
            <span>窗口 {current.context_window.toLocaleString()} tokens</span>
            {current.context_window_source === "probe" ? <span className="tag ok">探活取值</span> : null}
            {current.status === "up" ? (
              <span>{current.latency_ms} ms</span>
            ) : (
              <span className="warn">不可用</span>
            )}
          </>
        ) : (
          <span>加载中…</span>
        )}
      </div>
      {current && current.status === "down" && current.detail ? (
        <div className="picker-warn">{current.detail}</div>
      ) : null}
    </div>
  );
}
