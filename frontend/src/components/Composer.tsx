import { useEffect, useRef, useState } from "react";

interface Props {
  streaming: boolean;
  disabled?: boolean;
  onSend: (text: string) => void;
  onStop: () => void;
}

export function Composer({ streaming, disabled, onSend, onStop }: Props) {
  const [text, setText] = useState("");
  const ref = useRef<HTMLTextAreaElement | null>(null);

  useEffect(() => {
    const el = ref.current;
    if (!el) return;
    el.style.height = "auto";
    el.style.height = `${Math.min(el.scrollHeight, 220)}px`;
  }, [text]);

  const submit = () => {
    if (streaming || disabled) return;
    const value = text.trim();
    if (!value) return;
    onSend(value);
    setText("");
  };

  return (
    <div className="composer">
      <textarea
        ref={ref}
        value={text}
        rows={1}
        placeholder="输入问题，Enter 发送 / Shift+Enter 换行"
        onChange={(e) => setText(e.target.value)}
        onKeyDown={(e) => {
          if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) {
            e.preventDefault();
            submit();
          }
        }}
      />
      <div className="composer-actions">
        <span className="composer-hint">{text.length > 0 ? `${text.length} 字` : ""}</span>
        {streaming ? (
          <button className="btn-stop" onClick={onStop}>
            停止生成
          </button>
        ) : (
          <button className="btn-send" onClick={submit} disabled={disabled || !text.trim()}>
            发送
          </button>
        )}
      </div>
    </div>
  );
}
