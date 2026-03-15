"""WebSocket 传输层 — 连接管理、心跳、消息分发。

职责：
- 接受 Plugin 连接（hello 握手 → ping/pong 心跳）
- 按消息类型分发到 ChatHandler / SessionHandler
- 管理 bridge 监控后台任务
- 每次请求重置超时计时器
不包含任何业务逻辑（上下文组装、bridge 检查、摘要触发等）。
"""

from __future__ import annotations

import asyncio
import json
import sys
from typing import Any

from websockets.asyncio.server import serve as ws_serve, Server, ServerConnection
from websockets.exceptions import ConnectionClosed

from ..core.agent import ChatAgent
from ..core.bridge import BridgeManager
from ..core.context import ContextManager
from ..core.session import SessionManager
from ..config import ChatConfig
from .handlers import ChatHandler, SessionHandler


class WsServer:
    """WebSocket 服务器，管理 Plugin 连接和请求分发。"""

    def __init__(
        self,
        config: ChatConfig,
        agent: ChatAgent,
        session_mgr: SessionManager,
        context_mgr: ContextManager,
        bridge_mgr: BridgeManager,
        on_activity: asyncio.Event | None = None,
    ) -> None:
        self._config = config
        self._agent = agent
        self._bridge_mgr = bridge_mgr
        self._on_activity = on_activity
        self._server: Server | None = None
        self._client: ServerConnection | None = None
        self._ping_task: asyncio.Task | None = None
        self._bridge_monitor_task: asyncio.Task | None = None

        # 创建 handlers，注入发送回调
        self._chat_handler = ChatHandler(
            agent=agent,
            session_mgr=session_mgr,
            context_mgr=context_mgr,
            bridge_mgr=bridge_mgr,
            send_event=self._send_chat_event,
            send_message=self._send_message,
        )
        self._session_handler = SessionHandler(
            session_mgr=session_mgr,
            send_response=self._send_session_response,
        )

    async def start(self, host: str = "127.0.0.1") -> None:
        """启动 WS Server。"""
        self._server = await ws_serve(
            self._handle_connection,
            host,
            self._config.ws_port,
            ping_interval=None,
            ping_timeout=None,
        )
        self._log(f"WS Server 启动在 ws://{host}:{self._config.ws_port}")

    async def stop(self) -> None:
        """停止 WS Server。"""
        if self._ping_task and not self._ping_task.done():
            self._ping_task.cancel()
            try:
                await self._ping_task
            except asyncio.CancelledError:
                pass
        if self._server:
            self._server.close()
            try:
                await asyncio.wait_for(self._server.wait_closed(), timeout=3)
            except asyncio.TimeoutError:
                self._log("WS 连接处理器未在 3 秒内退出，强制关闭", "error")
        self._log("WS Server 已停止")

    def _log(self, msg: str, level: str = "info") -> None:
        prefix = "[remnote-chat]"
        if level == "error":
            print(f"{prefix} ERROR: {msg}", file=sys.stderr)
        else:
            print(f"{prefix} {msg}", file=sys.stderr)

    def _touch_activity(self) -> None:
        """通知 daemon 有活动，重置超时。"""
        if self._on_activity:
            self._on_activity.set()

    async def _handle_connection(self, ws: ServerConnection) -> None:
        """处理单个 Plugin 连接。"""
        self._client = ws
        self._touch_activity()
        self._log("Plugin 已连接")

        # 在当前 task 中启动 agent 的 MCP session
        await self._agent.restart()
        self._log("Agent MCP session 已启动（在连接 task 中）")

        # 启动后台 bridge 监控
        self._bridge_mgr.reset()
        self._bridge_monitor_task = asyncio.create_task(
            self._bridge_mgr.monitor_loop(
                lambda status, msg: self._push_bridge_status(ws, status, msg)
            )
        )

        # 启动心跳
        self._ping_task = asyncio.create_task(self._heartbeat(ws))

        try:
            async for raw in ws:
                if isinstance(raw, bytes):
                    raw = raw.decode("utf-8")
                try:
                    msg = json.loads(raw)
                except json.JSONDecodeError:
                    self._log(f"无效 JSON: {raw[:100]}", "error")
                    continue

                self._touch_activity()
                msg_type = msg.get("type", "")

                if msg_type == "hello":
                    self._log(f"Plugin hello: v{msg.get('version', '?')}")
                elif msg_type == "pong":
                    pass
                elif msg_type == "chat":
                    # 必须 await（不能 create_task）——确保 MCP 调用在同一 task
                    await self._chat_handler.handle(
                        msg.get("id", ""),
                        msg.get("sessionId", ""),
                        msg.get("message", ""),
                    )
                elif msg_type == "session_request":
                    asyncio.create_task(
                        self._session_handler.handle(
                            msg.get("id", ""),
                            msg.get("operation", ""),
                            msg.get("payload", {}),
                        )
                    )
                else:
                    self._log(f"未知消息类型: {msg_type}", "error")
        except ConnectionClosed:
            self._log("Plugin 连接断开")
        finally:
            if self._bridge_monitor_task and not self._bridge_monitor_task.done():
                self._bridge_monitor_task.cancel()
                try:
                    await self._bridge_monitor_task
                except asyncio.CancelledError:
                    pass
            self._bridge_mgr.reset()
            if self._ping_task and not self._ping_task.done():
                self._ping_task.cancel()
            try:
                await asyncio.wait_for(self._agent.stop(), timeout=3)
                self._log("Agent MCP session 已停止")
            except (RuntimeError, asyncio.TimeoutError):
                self._log("Agent MCP session 停止超时或失败，跳过", "error")
            self._client = None

    async def _heartbeat(self, ws: ServerConnection) -> None:
        """每 30 秒发送 ping。"""
        try:
            while True:
                await asyncio.sleep(30)
                try:
                    await ws.send(json.dumps({"type": "ping"}))
                except ConnectionClosed:
                    break
        except asyncio.CancelledError:
            pass

    # ── 发送回调（供 handlers 使用）──

    async def _send_chat_event(
        self, req_id: str, event: str, data: dict
    ) -> None:
        """发送 chat_stream 事件到 Plugin。"""
        payload = json.dumps(
            {"type": "chat_stream", "id": req_id, "event": event, "data": data},
            ensure_ascii=False,
        )
        if self._client:
            try:
                await self._client.send(payload)
            except ConnectionClosed:
                pass

    async def _send_session_response(
        self, req_id: str, result: Any = None, error: str | None = None
    ) -> None:
        """发送 session_response 到 Plugin。"""
        msg: dict[str, Any] = {"type": "session_response", "id": req_id}
        if error is not None:
            msg["error"] = error
        else:
            msg["result"] = result
        payload = json.dumps(msg, ensure_ascii=False)
        if self._client:
            try:
                await self._client.send(payload)
            except ConnectionClosed:
                pass

    async def _send_message(self, data: dict) -> None:
        """发送任意 JSON 消息到 Plugin（供 handlers 的通用回调）。"""
        if self._client:
            payload = json.dumps(data, ensure_ascii=False)
            try:
                await self._client.send(payload)
            except ConnectionClosed:
                pass

    async def _push_bridge_status(
        self, ws: ServerConnection, status: str, message: str = ""
    ) -> None:
        """推送 bridge 连接状态到 Plugin。"""
        payload = json.dumps(
            {"type": "bridge_status", "status": status, "message": message},
            ensure_ascii=False,
        )
        try:
            await ws.send(payload)
        except ConnectionClosed:
            pass
