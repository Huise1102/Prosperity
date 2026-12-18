"""请求入口的两道提示词约束：多主题承接、Markdown 能力边界。"""

from __future__ import annotations

from app.api.chat import _markdown_size_notice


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
