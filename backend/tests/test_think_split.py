from app.providers.think_split import ThinkSplitter


def run(chunks: list[str]) -> list[tuple[str, str]]:
    s = ThinkSplitter()
    out: list[tuple[str, str]] = []
    for c in chunks:
        out += s.feed(c)
    out += s.flush()
    return out


def merged(parts: list[tuple[str, str]], kind: str) -> str:
    return "".join(t for k, t in parts if k == kind)


def test_plain_text():
    parts = run(["你好", "，世界"])
    assert merged(parts, "text") == "你好，世界"
    assert merged(parts, "reasoning") == ""


def test_think_block_split():
    parts = run(["<think>", "想一下", "</think>", "答案"])
    assert merged(parts, "reasoning") == "想一下"
    assert merged(parts, "text") == "答案"


def test_tag_cut_across_chunks():
    """标签被拆到两个 chunk 是最容易写出 bug 的地方。"""
    parts = run(["<thi", "nk>思考", "</thi", "nk>正文"])
    assert merged(parts, "reasoning") == "思考"
    assert merged(parts, "text") == "正文"


def test_char_by_char():
    parts = run(list("<think>abc</think>xyz"))
    assert merged(parts, "reasoning") == "abc"
    assert merged(parts, "text") == "xyz"


def test_unclosed_think_flushes_as_reasoning():
    parts = run(["<think>只有思考没有结论"])
    assert merged(parts, "reasoning") == "只有思考没有结论"
    assert merged(parts, "text") == ""


def test_no_data_loss():
    src = "前面<think>中间</think>后面"
    parts = run([src[:3], src[3:6], src[6:]])
    assert merged(parts, "text") == "前面后面"
    assert merged(parts, "reasoning") == "中间"
    assert len(merged(parts, "text") + merged(parts, "reasoning")) == len(src) - len("<think>") - len("</think>")
