import { useRef } from "react";

interface Props {
  width: number;
  min: number;
  max: number;
  onChange: (width: number) => void;
  onCommit: () => void;
  onReset: () => void;
}

/**
 * 右栏的左边缘拖拽条。
 * - 指针捕获：拖出元素范围也不丢事件；
 * - 拖拽期间给 body 加 .resizing，全局 col-resize 光标 + 禁选中，避免拖到文字上选中一片；
 * - 键盘也能调（←/→ 24px），免得只能靠鼠标；双击回到默认宽度。
 */
export function PanelResizer({ width, min, max, onChange, onCommit, onReset }: Props) {
  const start = useRef<{ x: number; w: number } | null>(null);

  const clamp = (value: number) => Math.max(min, Math.min(max, value));

  const down = (e: React.PointerEvent<HTMLDivElement>) => {
    e.preventDefault();
    try {
      e.currentTarget.setPointerCapture(e.pointerId);
    } catch {
      /* 某些环境（含自动化）没有活跃指针，捕获失败也不影响后续 move/up */
    }
    start.current = { x: e.clientX, w: width };
    document.body.classList.add("resizing");
  };

  const move = (e: React.PointerEvent<HTMLDivElement>) => {
    if (!start.current) return;
    // 往左拖 = 变宽，所以是 start.x - clientX
    onChange(clamp(start.current.w + (start.current.x - e.clientX)));
  };

  const up = () => {
    if (!start.current) return;
    start.current = null;
    document.body.classList.remove("resizing");
    onCommit();
  };

  return (
    <div
      className="preview-resizer"
      role="separator"
      aria-orientation="vertical"
      aria-label="拖动调整预览宽度"
      aria-valuenow={width}
      aria-valuemin={min}
      aria-valuemax={max}
      tabIndex={0}
      title="拖动调整宽度（双击恢复默认）"
      onPointerDown={down}
      onPointerMove={move}
      onPointerUp={up}
      onPointerCancel={up}
      onDoubleClick={onReset}
      onKeyDown={(e) => {
        if (e.key !== "ArrowLeft" && e.key !== "ArrowRight") return;
        e.preventDefault();
        const step = e.key === "ArrowLeft" ? 24 : -24;   // 左箭头把它拉宽
        onChange(clamp(width + step));
        onCommit();
      }}
    />
  );
}
