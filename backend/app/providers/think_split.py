"""把正文里的 <think>…</think> 切成思考事件。

为什么需要：这台 AutoDL 上的 vLLM 启动时没加 --reasoning-parser qwen3，
Qwen3 的思考内容会原样出现在 delta.content 里（实测 content 以 "<think>\\n" 开头，
reasoning_content 恒为 null）。为了不动那个跑着 RAG 的进程，在客户端侧兼容。
"""

from __future__ import annotations

from .base import Provider  # noqa: F401  (仅为类型环境一致性)

OPEN = "<think>"
CLOSE = "</think>"


class ThinkSplitter:
    """流式状态机：缓存未闭合的残片，保证标签跨 chunk 也能被识别。"""

    HOLD = 8  # 至少缓存 8 个字符，防止 "<thi" + "nk>" 被拆开

    def __init__(self) -> None:
        self.inside = False
        self.buf = ""

    def feed(self, text: str) -> list[tuple[str, str]]:
        """返回 [(kind, text)]，kind ∈ {"text", "reasoning"}。"""
        if not text:
            return []
        self.buf += text
        out: list[tuple[str, str]] = []
        while True:
            tag = CLOSE if self.inside else OPEN
            idx = self.buf.find(tag)
            if idx < 0:
                if len(self.buf) > self.HOLD:
                    cut = len(self.buf) - self.HOLD
                    seg, self.buf = self.buf[:cut], self.buf[cut:]
                    out.append(("reasoning" if self.inside else "text", seg))
                break
            seg, self.buf = self.buf[:idx], self.buf[idx + len(tag):]
            if seg:
                out.append(("reasoning" if self.inside else "text", seg))
            self.inside = not self.inside
        return out

    def flush(self) -> list[tuple[str, str]]:
        if not self.buf:
            return []
        seg, self.buf = self.buf, ""
        return [("reasoning" if self.inside else "text", seg)]
