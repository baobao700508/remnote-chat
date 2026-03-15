"""请求处理器 — 聊天编排与会话 CRUD。

职责：
- ChatHandler: 聊天流程编排（加载会话→准备上下文→检查 bridge→流式转发→存回复→触发摘要/标题）
- SessionHandler: 会话 CRUD 路由
通过构造注入的回调函数发送消息，不直接接触 WebSocket。
"""

from __future__ import annotations

import asyncio
import json
import sys
from collections.abc import Awaitable, Callable
from typing import Any

from ..core.agent import ChatAgent
from ..core.bridge import BridgeManager
from ..core.context import ContextManager
from ..core.session import SessionManager


class ChatHandler:
    """聊天请求编排器。"""

    def __init__(
        self,
        agent: ChatAgent,
        session_mgr: SessionManager,
        context_mgr: ContextManager,
        bridge_mgr: BridgeManager,
        send_event: Callable[[str, str, dict], Awaitable[None]],
        send_message: Callable[[dict], Awaitable[None]],
    ) -> None:
        self._agent = agent
        self._session_mgr = session_mgr
        self._context_mgr = context_mgr
        self._bridge_mgr = bridge_mgr
        self._send_event = send_event
        self._send_message = send_message

    def _log(self, msg: str, level: str = "info") -> None:
        prefix = "[remnote-chat]"
        if level == "error":
            print(f"{prefix} ERROR: {msg}", file=sys.stderr)
        else:
            print(f"{prefix} {msg}", file=sys.stderr)

    async def handle(self, req_id: str, session_id: str, user_message: str) -> None:
        """处理聊天请求 — 流式转发 agent 事件。"""
        if not session_id or not user_message:
            await self._send_event(req_id, "error", {"error": "缺少 sessionId 或 message"})
            return

        try:
            # 加载或创建会话
            session = await self._session_mgr.get_or_load(session_id)
            if session is None:
                await self._send_event(req_id, "error", {"error": "会话不存在"})
                return

            # 存储用户消息
            await self._session_mgr.add_message(session_id, "user", user_message)

            # 重新加载以获取最新消息
            session = await self._session_mgr.get_or_load(session_id)
            if session is None:
                await self._send_event(req_id, "error", {"error": "会话不存在"})
                return

            # 检查 bridge 缓存状态
            if not self._bridge_mgr.ready:
                self._log("remnote-bridge 未就绪，阻止聊天", "error")
                await self._send_event(
                    req_id, "error",
                    {"error": "remnote-bridge 未就绪，请等待连接完成"},
                )
                return

            # 获取页面上下文
            focus = await self._bridge_mgr.get_focus_context()

            if focus.outline:
                self._log(f"页面上下文已注入 ({len(focus.outline)} 字符)")
            else:
                if focus.error:
                    self._log(f"上下文获取失败: {focus.error}", "error")
                else:
                    self._log("用户未聚焦任何文档")

            # 组装完整上下文
            combined_history = self._context_mgr.build_full_context(
                session.messages,
                user_message,
                existing_summary=session.info.summary,
                focus_outline=focus.outline,
            )

            # 流式聊天
            # 使用 asyncio.timeout + reschedule 实现每步超时，
            # 保持原生 async for（不丢事件）
            STREAM_STEP_TIMEOUT = 120
            full_response = ""
            event_count = 0
            self._log(f"开始流式聊天 (history={len(combined_history)}条)")
            try:
                loop = asyncio.get_event_loop()
                async with asyncio.timeout(STREAM_STEP_TIMEOUT) as cm:
                    async for event in self._agent.stream_chat(user_message, combined_history or None):
                        # 每收到一个事件，重置超时
                        cm.reschedule(loop.time() + STREAM_STEP_TIMEOUT)
                        event_count += 1
                        if event.type == "text_delta":
                            text = event.data.get("text", "")
                            full_response += text
                            await self._send_event(req_id, "text_delta", {"text": text})
                        elif event.type == "tool_call":
                            self._log(f"工具调用: {event.data.get('name', '?')}")
                            await self._send_event(req_id, "tool_call", event.data)
                        elif event.type == "tool_result":
                            self._log(f"工具结果: {event.data.get('name', '?')} → {event.data.get('status', '?')}")
                            await self._send_event(req_id, "tool_result", event.data)
                        elif event.type == "done":
                            if full_response:
                                await self._session_mgr.add_message(session_id, "assistant", full_response)
                            msg_count = session.info.message_count + 2
                            if self._context_mgr.needs_summary(msg_count, session.info.summary):
                                asyncio.create_task(self._generate_summary(session_id, session.info.summary))
                            if session.info.title == "New Chat" and session.info.message_count <= 1:
                                asyncio.create_task(self._auto_title(session_id, user_message))
                            await self._send_event(req_id, "done", {})
                        elif event.type == "error":
                            await self._send_event(req_id, "error", event.data)
                self._log(f"流式聊天结束 (共{event_count}个事件)")
            except TimeoutError:
                self._log(f"流式聊天超时（{STREAM_STEP_TIMEOUT}s 无事件，已收{event_count}个事件）", "error")
                if full_response:
                    await self._session_mgr.add_message(session_id, "assistant", full_response)
                await self._send_event(req_id, "error", {"error": f"模型响应超时（{STREAM_STEP_TIMEOUT}秒无响应）"})

        except Exception as e:
            self._log(f"聊天处理失败: {e}", "error")
            await self._send_event(req_id, "error", {"error": str(e)})

    async def _generate_summary(self, session_id: str, existing_summary: str | None) -> None:
        """后台任务：生成并存储对话摘要。"""
        try:
            messages = await self._session_mgr.get_history(session_id)
            prompt = self._context_mgr.build_summary_prompt(messages, existing_summary)
            summary = await self._agent.generate_summary(prompt)
            await self._session_mgr.update_summary(session_id, summary)
        except Exception as e:
            self._log(f"摘要生成失败: {e}", "error")

    async def _auto_title(self, session_id: str, first_message: str) -> None:
        """后台任务：根据首条消息自动生成会话标题。"""
        try:
            title = await self._agent.generate_title(first_message)
            await self._session_mgr.update_title(session_id, title)

            # 通知 Plugin 标题已更新
            await self._send_message({
                "type": "session_response",
                "id": "__auto_title__",
                "result": {"sessionId": session_id, "title": title, "event": "title_updated"},
            })
        except Exception as e:
            self._log(f"标题生成失败: {e}", "error")


class SessionHandler:
    """会话 CRUD 请求处理器。"""

    def __init__(
        self,
        session_mgr: SessionManager,
        send_response: Callable[[str, Any, str | None], Awaitable[None]],
    ) -> None:
        self._session_mgr = session_mgr
        self._send_response = send_response

    def _log(self, msg: str, level: str = "info") -> None:
        prefix = "[remnote-chat]"
        if level == "error":
            print(f"{prefix} ERROR: {msg}", file=sys.stderr)
        else:
            print(f"{prefix} {msg}", file=sys.stderr)

    async def handle(self, req_id: str, operation: str, payload: dict) -> None:
        """处理会话 CRUD 请求。"""
        try:
            result = await self._dispatch(operation, payload)
            await self._send_response(req_id, result, None)
        except Exception as e:
            self._log(f"会话操作失败 [{operation}]: {e}", "error")
            await self._send_response(req_id, None, str(e))

    async def _dispatch(self, operation: str, payload: dict) -> Any:
        """路由会话操作。"""
        if operation == "list":
            limit = payload.get("limit", 50)
            sessions = await self._session_mgr.list_sessions(limit)
            return [
                {
                    "id": s.id,
                    "title": s.title,
                    "createdAt": s.created_at,
                    "updatedAt": s.updated_at,
                    "messageCount": s.message_count,
                }
                for s in sessions
            ]

        elif operation == "create":
            title = payload.get("title", "New Chat")
            active = await self._session_mgr.create_session(title)
            return {
                "id": active.info.id,
                "title": active.info.title,
                "createdAt": active.info.created_at,
            }

        elif operation == "get":
            session_id = payload.get("sessionId", "")
            session = await self._session_mgr.get_or_load(session_id)
            if session is None:
                raise ValueError("会话不存在")
            return {
                "id": session.info.id,
                "title": session.info.title,
                "createdAt": session.info.created_at,
                "updatedAt": session.info.updated_at,
                "messageCount": session.info.message_count,
            }

        elif operation == "delete":
            session_id = payload.get("sessionId", "")
            ok = await self._session_mgr.delete_session(session_id)
            if not ok:
                raise ValueError("会话不存在")
            return {"ok": True}

        elif operation == "rename":
            session_id = payload.get("sessionId", "")
            title = payload.get("title", "")
            await self._session_mgr.update_title(session_id, title)
            return {"ok": True}

        elif operation == "history":
            session_id = payload.get("sessionId", "")
            limit = payload.get("limit")
            messages = await self._session_mgr.get_history(session_id, limit)
            return [
                {
                    "id": m.id,
                    "role": m.role,
                    "content": m.content,
                    "timestamp": m.timestamp,
                }
                for m in messages
            ]

        else:
            raise ValueError(f"未知操作: {operation}")
