"""ContextManager 单元测试。"""

import pytest

from remnote_chat.core.context import ContextManager, estimate_tokens
from remnote_chat.models import Message


def _msg(role: str, content: str, idx: int = 0) -> Message:
    return Message(
        id=f"m{idx}",
        session_id="s1",
        role=role,
        content=content,
        timestamp=float(idx),
    )


def test_estimate_tokens():
    assert estimate_tokens("") == 1  # minimum 1
    assert estimate_tokens("hello world") == 2  # 11 chars / 4 ≈ 2
    assert estimate_tokens("你好世界测试") == 1  # 6 chars / 4 = 1 (minimum 1)


def test_prepare_messages_basic():
    cm = ContextManager(system_prompt="You are helpful.", max_history_tokens=1000)
    history = [
        _msg("user", "Hello", 0),
        _msg("assistant", "Hi!", 1),
    ]
    prepared = cm.prepare_messages(history)

    assert len(prepared.messages) == 3  # system + 2 messages
    assert prepared.messages[0]["role"] == "system"
    assert not prepared.was_truncated
    assert not prepared.summary_used


def test_prepare_messages_truncation():
    cm = ContextManager(system_prompt="sys", max_history_tokens=20)
    history = [_msg("user", "x" * 100, i) for i in range(10)]

    prepared = cm.prepare_messages(history)
    assert prepared.was_truncated
    assert len(prepared.messages) < 11  # system + fewer than 10


def test_prepare_messages_with_summary():
    cm = ContextManager(system_prompt="sys", max_history_tokens=500)
    history = [_msg("user", "recent msg", 0)]

    prepared = cm.prepare_messages(history, existing_summary="Earlier we discussed X.")

    assert prepared.summary_used
    # system + summary + message
    assert len(prepared.messages) == 3
    assert "摘要" in prepared.messages[1]["content"]


def test_needs_summary():
    cm = ContextManager(system_prompt="sys", summary_threshold=10)

    assert not cm.needs_summary(5, None)
    assert cm.needs_summary(10, None)
    assert cm.needs_summary(20, "old summary")
    assert not cm.needs_summary(15, None)


def test_build_summary_prompt():
    cm = ContextManager(system_prompt="sys")
    messages = [
        _msg("user", "What is RemNote?", 0),
        _msg("assistant", "It's a knowledge management tool.", 1),
    ]

    prompt = cm.build_summary_prompt(messages)
    assert "用户" in prompt
    assert "助手" in prompt
    assert "摘要" in prompt


def test_build_summary_prompt_with_existing():
    cm = ContextManager(system_prompt="sys")
    messages = [_msg("user", "new question", 0)]

    prompt = cm.build_summary_prompt(messages, existing_summary="We talked about X.")
    assert "已有摘要" in prompt
    assert "We talked about X." in prompt


# ── build_full_context 测试 ──


def test_build_full_context_with_focus():
    cm = ContextManager(system_prompt="You are helpful.", max_history_tokens=2000)
    history = [
        _msg("user", "Hello", 0),
        _msg("assistant", "Hi!", 1),
        _msg("user", "What is this?", 2),
    ]

    result = cm.build_full_context(
        history,
        user_message="What is this?",
        focus_outline="# My Document\n- Item 1\n- Item 2",
    )

    # 第一条应该是焦点上下文
    assert result[0]["role"] == "system"
    assert "当前页面上下文" in result[0]["content"]
    assert "My Document" in result[0]["content"]

    # user_message 不应出现在历史中（agent 会作为单独参数传入）
    user_contents = [m["content"] for m in result if m["role"] == "user"]
    assert "What is this?" not in user_contents

    # 其余历史消息应保留
    assert any(m["content"] == "Hello" for m in result)
    assert any(m["content"] == "Hi!" for m in result)


def test_build_full_context_without_focus():
    cm = ContextManager(system_prompt="sys", max_history_tokens=2000)
    history = [_msg("user", "Hello", 0)]

    result = cm.build_full_context(
        history,
        user_message="Hello",
        focus_outline=None,
    )

    # 焦点上下文应提示未聚焦
    assert result[0]["role"] == "system"
    assert "未聚焦" in result[0]["content"]


def test_build_full_context_with_summary():
    cm = ContextManager(system_prompt="sys", max_history_tokens=2000)
    history = [
        _msg("user", "Tell me about X", 0),
        _msg("assistant", "X is...", 1),
        _msg("user", "And Y?", 2),
    ]

    result = cm.build_full_context(
        history,
        user_message="And Y?",
        existing_summary="Earlier discussion about X.",
        focus_outline="# Page",
    )

    # 应包含焦点上下文和摘要
    contents = [m["content"] for m in result if m["role"] == "system"]
    assert any("当前页面上下文" in c for c in contents)
    assert any("摘要" in c for c in contents)
