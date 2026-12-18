import { useEffect, useRef, useSyncExternalStore } from "react";
import type { ReactNode } from "react";

export interface MenuItemDef {
  label: string;
  hint?: string;
  onSelect: () => void;
  disabled?: boolean;
}

export interface MenuGroupDef {
  label: string;
  icon?: ReactNode;
  items: MenuItemDef[];
  active?: boolean;
}

interface Props {
  groups: MenuGroupDef[];
}

/* 同一时刻只允许一个菜单展开：筛选和图标的菜单条是两个实例，得共享状态 */
let openKey: string | null = null;
const listeners = new Set<() => void>();

function subscribe(fn: () => void): () => void {
  listeners.add(fn);
  return () => {
    listeners.delete(fn);
  };
}

function getOpenKey(): string | null {
  return openKey;
}

function setOpenKey(next: string | null): void {
  openKey = next;
  for (const fn of listeners) fn();
}

/** 自绘菜单条：点击展开、悬停切换、点外面或 Esc 关闭 */
export function MenuBar({ groups }: Props) {
  const instance = useRef(`m${Math.random().toString(36).slice(2, 8)}`).current;
  const shared = useSyncExternalStore(subscribe, getOpenKey, getOpenKey);
  const open = shared && shared.startsWith(`${instance}:`) ? Number(shared.split(":")[1]) : null;
  const boxRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    if (open === null) return;
    const onDown = (e: MouseEvent) => {
      if (!boxRef.current?.contains(e.target as Node)) setOpenKey(null);
    };
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") setOpenKey(null);
    };
    window.addEventListener("mousedown", onDown);
    window.addEventListener("keydown", onKey);
    return () => {
      window.removeEventListener("mousedown", onDown);
      window.removeEventListener("keydown", onKey);
    };
  }, [open]);

  const toggle = (index: number) => {
    setOpenKey(open === index ? null : `${instance}:${index}`);
  };

  return (
    <div className="menubar" ref={boxRef}>
      {groups.map((group, index) => (
        <div className="menu-group" key={group.label}>
          <button
            className={`menu-btn${group.icon ? " icon" : ""}${open === index ? " open" : ""}${
              group.active ? " on" : ""
            }`}
            onClick={() => toggle(index)}
            onMouseEnter={() => {
              if (open !== null && open !== index) setOpenKey(`${instance}:${index}`);
            }}
            title={group.icon ? group.label : undefined}
            aria-label={group.icon ? group.label : undefined}
            aria-haspopup="menu"
            aria-expanded={open === index}
          >
            {group.icon || group.label}
          </button>

          {open === index ? (
            <div className="menu-pop" role="menu">
              {group.items.map((item) => (
                <button
                  key={item.label}
                  className="menu-item"
                  role="menuitem"
                  disabled={item.disabled}
                  onClick={() => {
                    setOpenKey(null);
                    item.onSelect();
                  }}
                >
                  <span>{item.label}</span>
                  {item.hint ? <span className="menu-hint">{item.hint}</span> : null}
                </button>
              ))}
            </div>
          ) : null}
        </div>
      ))}
    </div>
  );
}
