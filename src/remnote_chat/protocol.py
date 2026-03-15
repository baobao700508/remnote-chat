"""WS 协议类型定义。

Plugin → Daemon:
  hello          — 握手
  chat           — 聊天请求
  session_request — 会话 CRUD
  pong           — 心跳响应

Daemon → Plugin:
  chat_stream      — 流式聊天事件
  session_response — 会话操作结果
  ping             — 心跳
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


# ── Plugin → Daemon ──


@dataclass
class HelloMessage:
    """Plugin 连接后发送的握手消息。"""
    type: str = "hello"  # always "hello"
    version: str = ""
    capabilities: list[str] = field(default_factory=list)


@dataclass
class ChatMessage:
    """Plugin 发送的聊天请求。"""
    type: str = "chat"
    id: str = ""
    sessionId: str = ""
    message: str = ""


@dataclass
class SessionRequest:
    """Plugin 发送的会话操作请求。"""
    type: str = "session_request"
    id: str = ""
    operation: str = ""  # "list" | "create" | "get" | "delete" | "rename" | "history"
    payload: dict[str, Any] = field(default_factory=dict)


# ── Daemon → Plugin ──


@dataclass
class ChatStreamEvent:
    """Daemon 发送的流式聊天事件。"""
    type: str = "chat_stream"
    id: str = ""
    event: str = ""  # "text_delta" | "tool_call" | "tool_result" | "done" | "error"
    data: dict[str, Any] = field(default_factory=dict)


@dataclass
class SessionResponse:
    """Daemon 发送的会话操作结果。"""
    type: str = "session_response"
    id: str = ""
    result: Any = None
    error: str | None = None


@dataclass
class PingMessage:
    """Daemon 发送的心跳。"""
    type: str = "ping"
