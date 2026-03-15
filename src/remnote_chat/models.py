"""Pydantic data models — shared across all modules."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass
class SessionInfo:
    """会话元信息（不含消息内容）。"""

    id: str
    title: str
    created_at: float
    updated_at: float
    message_count: int
    summary: str | None = None


@dataclass
class Message:
    """单条聊天消息。"""

    id: str
    session_id: str
    role: str  # "user" | "assistant" | "system"
    content: str
    timestamp: float


@dataclass
class ActiveSession:
    """内存中的活跃会话（带消息缓存）。"""

    info: SessionInfo
    messages: list[Message] = field(default_factory=list)


@dataclass
class StreamEvent:
    """Agent 流式输出的单个事件。"""

    type: str  # "text_delta" | "tool_call" | "tool_result" | "done" | "error"
    data: dict[str, Any] = field(default_factory=dict)


@dataclass
class PreparedContext:
    """截断/摘要处理后，准备发送给 LLM 的消息列表。"""

    messages: list[dict[str, str]]
    total_tokens: int
    was_truncated: bool
    summary_used: bool
