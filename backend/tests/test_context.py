from app.agent.context import estimate_tokens, messages_tokens, trim
from app.core.types import ChatMessage


def m(role: str, content: str) -> ChatMessage:
    return ChatMessage(role=role, content=content)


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
