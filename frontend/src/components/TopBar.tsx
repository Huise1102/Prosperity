import { useState } from "react";
import { MenuBar } from "./MenuBar";
import type { MenuGroupDef } from "./MenuBar";
import type { DesktopBridge, SessionFilter } from "../types";

interface Props {
  collapsed: boolean;
  onToggleSidebar: () => void;
  query: string;
  onQuery: (value: string) => void;
  filter: SessionFilter;
  onFilter: (value: SessionFilter) => void;
  onAbout: () => void;
  panelOpen: boolean;
  onTogglePanel: () => void;
  desktop?: DesktopBridge;
}

const FILTER_LABEL: Record<SessionFilter, string> = {
  all: "全部会话",
  today: "今天",
  week: "近 7 天",
};

const PanelIcon = (
  <svg viewBox="0 0 16 16" width="16" height="16" fill="none" aria-hidden="true">
    <rect x="2.2" y="3.2" width="11.6" height="9.6" rx="2" stroke="currentColor" strokeWidth="1.3" />
    <path d="M6.4 3.4v9.2" stroke="currentColor" strokeWidth="1.3" />
  </svg>
);

const SearchIcon = (
  <svg viewBox="0 0 16 16" width="16" height="16" fill="none" aria-hidden="true">
    <circle cx="7.2" cy="7.2" r="4.1" stroke="currentColor" strokeWidth="1.3" />
    <path d="M10.3 10.3 13.6 13.6" stroke="currentColor" strokeWidth="1.3" strokeLinecap="round" />
  </svg>
);

const PanelToggleIcon = (
  <svg viewBox="0 0 16 16" width="16" height="16" fill="none" aria-hidden="true">
    <rect x="2.2" y="2.6" width="11.6" height="10.8" rx="2" stroke="currentColor" strokeWidth="1.3" />
    <path d="M10.4 2.8v10.4" stroke="currentColor" strokeWidth="1.3" />
    <path d="M6.4 5.8l1.6 1.6-1.6 1.6" stroke="currentColor" strokeWidth="1.2" strokeLinecap="round" strokeLinejoin="round" />
  </svg>
);

const FunnelIcon = (
  <svg viewBox="0 0 16 16" width="16" height="16" fill="none" aria-hidden="true">
    <path
      d="M2.6 3.4h10.8L9.4 8.3v4.1l-2.8-1.5V8.3L2.6 3.4Z"
      stroke="currentColor"
      strokeWidth="1.3"
      strokeLinejoin="round"
    />
  </svg>
);

export function TopBar({
  collapsed,
  onToggleSidebar,
  query,
  onQuery,
  filter,
  onFilter,
  onAbout,
  panelOpen,
  onTogglePanel,
  desktop,
}: Props) {
  const [searchOpen, setSearchOpen] = useState(false);

  const edit = (action: "undo" | "redo" | "cut" | "copy" | "paste" | "selectAll") => {
    if (desktop) desktop.edit(action);
    else document.execCommand(action);
  };

  const groups: MenuGroupDef[] = [
    {
      label: "编辑(E)",
      items: [
        { label: "撤销", hint: "Ctrl+Z", onSelect: () => edit("undo") },
        { label: "重做", hint: "Ctrl+Y", onSelect: () => edit("redo") },
        { label: "剪切", hint: "Ctrl+X", onSelect: () => edit("cut") },
        { label: "复制", hint: "Ctrl+C", onSelect: () => edit("copy") },
        { label: "粘贴", hint: "Ctrl+V", onSelect: () => edit("paste") },
        { label: "全选", hint: "Ctrl+A", onSelect: () => edit("selectAll") },
      ],
    },
  ];

  if (desktop) {
    groups.push({
      label: "窗口(W)",
      items: [
        { label: "最小化", onSelect: () => desktop.minimize() },
        { label: "最大化 / 还原", onSelect: () => desktop.toggleMaximize() },
        { label: "全屏", hint: "F11", onSelect: () => desktop.windowAction("fullscreen") },
        { label: "开发者工具", hint: "Ctrl+Shift+I", onSelect: () => desktop.windowAction("devtools") },
        { label: "关闭窗口", onSelect: () => desktop.close() },
      ],
    });
    groups.push({
      label: "帮助(H)",
      items: [
        { label: "打开文档 README", onSelect: () => desktop.openDoc("readme") },
        { label: "查看方案", onSelect: () => desktop.openDoc("plan") },
      ],
    });
  }

  groups.push({
    label: "关于(A)",
    items: [{ label: "关于 Prosperity Harness", onSelect: onAbout }],
  });

  return (
    <header
      className="topbar"
      onDoubleClick={(e) => {
        if (e.target === e.currentTarget) desktop?.toggleMaximize();
      }}
    >
      <button
        className={`iconbtn${searchOpen ? " on" : ""}`}
        onClick={() => {
          setSearchOpen((v) => {
            if (v) onQuery("");
            return !v;
          });
        }}
        title="搜索会话"
        aria-label="搜索会话"
      >
        {SearchIcon}
      </button>

      <MenuBar
        groups={[
          {
            label: `筛选会话：${FILTER_LABEL[filter]}`,
            icon: FunnelIcon,
            active: filter !== "all",
            items: (Object.keys(FILTER_LABEL) as SessionFilter[]).map((key) => ({
              label: FILTER_LABEL[key],
              hint: filter === key ? "当前" : undefined,
              onSelect: () => onFilter(key),
            })),
          },
        ]}
      />

      <button
        className="iconbtn"
        onClick={onToggleSidebar}
        title={collapsed ? "展开侧边栏" : "收起侧边栏"}
        aria-label={collapsed ? "展开侧边栏" : "收起侧边栏"}
      >
        {PanelIcon}
      </button>

      <span className="topbar-divider" aria-hidden="true" />

      {searchOpen ? (
        <div className="search-box">
          <input
            className="search-input"
            autoFocus
            value={query}
            placeholder="搜索会话标题，Esc 关闭"
            onChange={(e) => onQuery(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Escape") {
                onQuery("");
                setSearchOpen(false);
              }
            }}
          />
        </div>
      ) : (
        <MenuBar groups={groups} />
      )}

      <div className="topbar-right">
        <button
          className={`iconbtn${panelOpen ? " on" : ""}`}
          onClick={onTogglePanel}
          title={panelOpen ? "收起活动栏" : "展开活动栏"}
          aria-label={panelOpen ? "收起活动栏" : "展开活动栏"}
        >
          {PanelToggleIcon}
        </button>

        {desktop ? (
          <div className="win-controls">
            <button onClick={() => desktop.minimize()} title="最小化" aria-label="最小化">
              <svg viewBox="0 0 10 10" width="10" height="10" aria-hidden="true">
                <path d="M2 5h6" stroke="currentColor" strokeWidth="1.2" strokeLinecap="round" />
              </svg>
            </button>
            <button onClick={() => desktop.toggleMaximize()} title="最大化" aria-label="最大化">
              <svg viewBox="0 0 10 10" width="10" height="10" aria-hidden="true">
                <rect x="2.2" y="2.2" width="5.6" height="5.6" rx="1" fill="none" stroke="currentColor" strokeWidth="1.1" />
              </svg>
            </button>
            <button className="win-close" onClick={() => desktop.close()} title="关闭" aria-label="关闭">
              <svg viewBox="0 0 10 10" width="10" height="10" aria-hidden="true">
                <path d="M2.4 2.4l5.2 5.2M7.6 2.4L2.4 7.6" stroke="currentColor" strokeWidth="1.2" strokeLinecap="round" />
              </svg>
            </button>
          </div>
        ) : null}
      </div>
    </header>
  );
}
