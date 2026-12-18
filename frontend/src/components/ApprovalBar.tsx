import { useState } from "react";
import type { ApprovalInfo } from "../types";

interface Props {
  approval: ApprovalInfo;
  onDecide: (allow: boolean) => void;
}

/**
 * 写盘前的确认条：默认收起 diff，只显示「要改哪个文件、几行」。
 * 不自动批准也不自动拒绝——等不到人点时后端 5 分钟后按拒绝收尾。
 */
export function ApprovalBar({ approval, onDecide }: Props) {
  const [open, setOpen] = useState(false);

  return (
    <div className={`approval${open ? " open" : ""}`}>
      <div className="approval-head">
        <span className="approval-icon" aria-hidden="true">
          <svg viewBox="0 0 16 16" width="15" height="15" fill="none">
            <path
              d="M8 1.9 14 4v4.3c0 3-2.4 5-6 5.8-3.6-.8-6-2.8-6-5.8V4l6-2.1Z"
              stroke="currentColor"
              strokeWidth="1.2"
              strokeLinejoin="round"
            />
            <path d="M8 6.2v2.6M8 10.7v.1" stroke="currentColor" strokeWidth="1.3" strokeLinecap="round" />
          </svg>
        </span>
        <span className="approval-text">
          模型想{approval.created ? "新建" : "修改"} <code>{approval.path}</code>
          <span className="tc-add">+{approval.added}</span>
          <span className="tc-del">−{approval.removed}</span>
        </span>
        <button className="btn-ghost tiny" onClick={() => setOpen((v) => !v)}>
          {open ? "收起 diff" : "看 diff"}
        </button>
        <button className="btn-approve" onClick={() => onDecide(true)}>
          允许
        </button>
        <button className="btn-deny" onClick={() => onDecide(false)}>
          拒绝
        </button>
      </div>

      {open ? (
        <div className="approval-diff">
          {approval.tool === "run_shell" ? (
            <pre className="approval-cmd">{approval.diff}</pre>
          ) : approval.diff ? (
            approval.diff.split("\n").map((line, i) => {
              let kind = "";
              if (line.startsWith("+++") || line.startsWith("---")) kind = " file";
              else if (line.startsWith("@@")) kind = " hunk";
              else if (line.startsWith("+")) kind = " add";
              else if (line.startsWith("-")) kind = " del";
              return (
                <div className={`diff-line${kind}`} key={i}>
                  {line || " "}
                </div>
              );
            })
          ) : (
            <div className="preview-note">这个改动没有可预览的内容</div>
          )}
        </div>
      ) : null}
    </div>
  );
}
