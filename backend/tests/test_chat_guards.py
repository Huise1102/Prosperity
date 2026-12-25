"""请求入口的提示词约束：多主题承接、Markdown 能力边界、真实时间、承接追问。"""

from __future__ import annotations

from app.api.chat import _followup_merge, _followup_notice, _markdown_size_notice, _now_notice


def test_md_size_notice_uses_recent_md_path():
    notice = _markdown_size_notice(
        "把标题加大一个字号", [{"content": "@harness方案.md 改一下标题"}]
    )
    assert "Markdown 能力约束" in notice
    assert "## → #" in notice


def test_md_size_notice_requires_size_intent():
    assert _markdown_size_notice("总结一下", [{"content": "@a.md"}]) == ""


def test_md_size_notice_ignores_non_markdown():
    assert _markdown_size_notice("把字体加大", [{"content": "看看 report.docx"}]) == ""


def test_followup_merge_fills_short_answer_to_question():
    """上一轮在追问城市，这一轮只补「苏州」→ 本轮输入必须补全成完整问题。"""
    history = [
        {"role": "user", "content": "今天天气怎么样"},
        {"role": "assistant", "content": "请提供您所在的城市或地区，我再帮你查天气。"},
    ]
    merged = _followup_merge("苏州", history)
    assert merged == "今天天气怎么样 苏州"
    notice = _followup_notice("苏州", merged)
    assert "承接提示" in notice
    assert "苏州" in notice


def test_followup_merge_requires_previous_question():
    history = [
        {"role": "user", "content": "你好"},
        {"role": "assistant", "content": "你好，有什么可以帮你？"},
    ]
    # 上一轮不是「缺参数追问」时不补全
    assert _followup_merge("苏州", history) == ""
    # 这一轮本身就是完整问句时也不补全
    assert _followup_merge("苏州天气怎么样", history) == ""


def test_now_notice_carries_real_date():
    notice = _now_notice()
    assert "当前时间" in notice
    assert "星期" in notice
    assert "2023" not in notice
