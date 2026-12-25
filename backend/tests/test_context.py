from app.agent.context import estimate_tokens, mask_observations, messages_tokens, trim
from app.core.types import ChatMessage


def m(role: str, content: str) -> ChatMessage:
    return ChatMessage(role=role, content=content)


def tool(i: int, content: str) -> ChatMessage:
    return ChatMessage(role="tool", content=content, name="read_file", tool_call_id=f"c{i}")


def test_masks_old_tool_outputs_but_keeps_recent():
    msgs = [tool(i, "x" * 2000) for i in range(8)]
    out, masked = mask_observations(msgs)
    assert len(masked) == 7                 # 8 - MASK_KEEP(1)
    assert "已省略" in out[0].content
    assert out[0].tool_call_id == "c0"      # 配对信息不能丢
    assert out[-1].content == "x" * 2000    # 只保留最后一次的原文


def test_mask_skips_small_outputs():
    msgs = [tool(i, "ok") for i in range(8)]
    _, masked = mask_observations(msgs)
    assert masked == []


def test_mask_keeps_last_of_three():
    """一轮里 search→fetch→fetch：回答那轮只留最后一次结果，前两次换成占位符。"""
    msgs = [tool(1, "s" * 1200), tool(2, "p" * 3000), tool(3, "q" * 3000)]
    out, masked = mask_observations(msgs)
    assert masked == ["read_file", "read_file"]
    assert "已省略" in out[0].content and "已省略" in out[1].content
    assert out[2].content == "q" * 3000


def test_estimate_chinese_and_ascii():
    assert estimate_tokens("你好世界") == 4
    assert estimate_tokens("abcdefgh") == 2
    assert estimate_tokens("") == 0


def test_system_never_trimmed():
    system = m("system", "你是助手")
    # 12000 个 ascii ≈ 3000 token，确保这一轮真的超预算被丢掉
    history = [m("user", "x" * 12000), m("assistant", "y" * 12000), m("user", "最后一句")]
    out = trim([system, *history], context_window=4096, max_tokens=1024)
    assert out[0].role == "system"
    assert out[-1].content == "最后一句"
    assert len(out) < len(history) + 1


def test_drops_whole_turns_not_half():
    msgs = [
        m("system", "s"),
        m("user", "第一轮问题"),
        m("assistant", "第一轮回答"),
        m("user", "第二轮问题"),
        m("assistant", "第二轮回答"),
        m("user", "当前问题"),
    ]
    out = trim(msgs, context_window=600, max_tokens=256)
    # 不允许出现 user 紧跟 user、也不允许历史以 assistant 开头
    assert out[0].role == "system"
    assert out[1].role == "user"
    for a, b in zip(out[1:], out[2:]):
        assert not (a.role == "user" and b.role == "user")
    assert out[-1].content == "当前问题"


def test_fits_within_budget():
    msgs = [m("system", "s")] + [m("user", "啊" * 200), m("assistant", "好" * 200)] * 20
    out = trim(msgs, context_window=2048, max_tokens=256)
    assert len(out) < len(msgs)
    assert out[-1].content == "好" * 200


def test_trim_notice_merged_into_system():
    """裁剪后要留一句「历史已丢、动手前先取证」，且不能破坏 system→user 顺序。"""
    msgs = [
        m("system", "s"),
        m("user", "x" * 8000),
        m("assistant", "y" * 8000),
        m("user", "当前问题"),
    ]
    out = trim(msgs, context_window=1200, max_tokens=256)
    assert out[0].role == "system"
    assert "已被裁剪" in out[0].content and "read_file" in out[0].content
    assert out[1].role == "user"
    assert out[-1].content == "当前问题"


def test_trim_notice_merged_into_system():
    """裁剪后要留一句「历史已丢、动手前先取证」，且不能破坏 system→user 顺序。"""
    msgs = [
        m("system", "s"),
        m("user", "x" * 8000),
        m("assistant", "y" * 8000),
        m("user", "当前问题"),
    ]
    out = trim(msgs, context_window=1200, max_tokens=256)
    assert out[0].role == "system"
    assert "已被裁剪" in out[0].content and "read_file" in out[0].content
    assert out[1].role == "user"
    assert out[-1].content == "当前问题"
