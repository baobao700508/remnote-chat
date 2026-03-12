"""ContextManager 单元测试。"""

import pytest

from remnote_chat.context import ContextManager, estimate_tokens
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
    assert estimate_tokens("你好世界测试") == 4  # 18 bytes in UTF-8 but 6 chars → 6*3/4 in len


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
