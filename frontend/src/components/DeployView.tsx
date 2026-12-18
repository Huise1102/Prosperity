import { useEffect, useState } from "react";
import { fetchTree } from "../api/client";
import type { FsEntry } from "../types";

/** 右侧「部署站点」视图：选择要发布的项目，获取可分享链接。 */
export function DeployView() {
  const [entries, setEntries] = useState<FsEntry[] | null>(null);
  const [selected, setSelected] = useState<string>("");
  const [status, setStatus] = useState<string>("");

  useEffect(() => {
    fetchTree("")
      .then((t) => setEntries(t.entries || []))
      .catch(() => setEntries([]));
  }, []);

  const candidates = (entries || []).filter((e) => e.kind === "dir" && !e.name.startsWith(".") && e.name !== "node_modules");

  const deploy = () => {
    if (!selected) {
      setStatus("请先选择一个要发布的项目目录");
      return;
    }
    setStatus(`「${selected}」的部署已排队。当前为本地框架，发布到公网需接入部署服务，即将支持。`);
  };

  return (
    <div className="deploy">
      <div className="deploy-head">
        <div className="summary-head">部署站点</div>
        <p className="deploy-desc">选择工作区里的一个项目，发布为可分享的在线链接。</p>
      </div>

      <div className="deploy-select">
        <span className="deploy-label">项目目录</span>
        <select value={selected} onChange={(e) => setSelected(e.target.value)}>
          <option value="">— 选择项目 —</option>
          {candidates.map((e) => (
            <option key={e.name} value={e.name}>
              {e.name}/
            </option>
          ))}
        </select>
      </div>

      <button className="btn-ghost" onClick={deploy} disabled={!selected}>
        发布
      </button>

      {status ? <div className="deploy-status">{status}</div> : null}
    </div>
  );
}
