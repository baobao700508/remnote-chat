"""守护进程主逻辑 — asyncio 事件循环。

启动流程：
1. 加载配置
2. 初始化 storage → session_mgr → agent → context_mgr → bridge_mgr
3. 启动 WS Server
4. 启动 Plugin 静态文件服务器
5. 写 PID 文件
6. 通过 pipe 通知父进程 ready
7. 超时定时器（无活动自动关闭）
8. 信号处理（SIGTERM 优雅关闭）
9. 等待关闭
"""

from __future__ import annotations

import asyncio
import os
import signal
import sys

from ..core.agent import ChatAgent, DEFAULT_SYSTEM_PROMPT
from ..core.bridge import BridgeManager
from ..core.context import ContextManager
from ..core.session import SessionManager
from ..core.storage import ChatStorage
from ..config import ChatConfig
from ..pid import write_pid, remove_pid
from .plugin_server import start_plugin_server
from ..server.transport import WsServer


async def run_daemon(config: ChatConfig, ready_fd: int | None = None) -> None:
    """守护进程主循环。"""
    # ── 初始化组件 ──
    storage = ChatStorage(config.db_path)
    await storage.open()

    session_mgr = SessionManager(storage)

    agent = ChatAgent(
        endpoint=config.endpoint,
        model_name=config.model,
        api_key=config.api_key,
        mcp_command=config.mcp_command,
        mcp_args=config.mcp_args.split(),
        system_prompt=config.system_prompt or None,
    )
    # 注意：不在此处 start() agent
    # MCP session 的 anyio cancel scope 必须在使用它的同一 asyncio task 中创建
    # agent 会在 WS 连接 handler 的 task 中延迟启动

    prompt = config.system_prompt if config.system_prompt else DEFAULT_SYSTEM_PROMPT
    context_mgr = ContextManager(
        system_prompt=prompt,
        max_history_tokens=config.max_history_tokens,
        summary_threshold=config.summary_threshold,
    )

    bridge_mgr = BridgeManager()

    # 活动事件：WS Server 收到请求时 set()，daemon 定时器监听
    activity_event = asyncio.Event()

    ws_server = WsServer(
        config=config,
        agent=agent,
        session_mgr=session_mgr,
        context_mgr=context_mgr,
        bridge_mgr=bridge_mgr,
        on_activity=activity_event,
    )
    await ws_server.start()

    # ── Plugin 静态文件服务器 ──
    plugin_http = start_plugin_server(host="127.0.0.1", port=config.plugin_port)

    # ── PID + ready 通知 ──
    write_pid()
    _log(f"守护进程启动 (PID={os.getpid()}, ws={config.ws_port}, plugin={config.plugin_port})")

    _notify_ready(ready_fd)

    # ── 信号处理 ──
    shutdown_event = asyncio.Event()

    if sys.platform == "win32":
        # Windows: asyncio 不支持 add_signal_handler，使用 signal.signal 替代
        def _win_handler(signum: int, frame: object) -> None:
            _log("收到终止信号，准备关闭...")
            shutdown_event.set()

        signal.signal(signal.SIGTERM, _win_handler)
        signal.signal(signal.SIGINT, _win_handler)
        # SIGBREAK = CTRL_BREAK_EVENT，disconnect 用它来通知关闭
        if hasattr(signal, "SIGBREAK"):
            signal.signal(signal.SIGBREAK, _win_handler)
    else:
        # Unix: 使用 asyncio signal handler（线程安全）
        loop = asyncio.get_running_loop()

        def _handle_signal() -> None:
            _log("收到终止信号，准备关闭...")
            shutdown_event.set()

        for sig in (signal.SIGTERM, signal.SIGINT):
            loop.add_signal_handler(sig, _handle_signal)

    # ── 超时定时器 ──
    timeout_seconds = config.daemon_timeout_minutes * 60

    async def _timeout_watcher() -> None:
        while not shutdown_event.is_set():
            activity_event.clear()
            try:
                await asyncio.wait_for(activity_event.wait(), timeout=timeout_seconds)
            except asyncio.TimeoutError:
                _log(f"无活动 {config.daemon_timeout_minutes} 分钟，自动关闭")
                shutdown_event.set()
                return

    timeout_task = asyncio.create_task(_timeout_watcher())

    # ── 等待关闭 ──
    await shutdown_event.wait()

    # ── 清理 ──
    _log("正在关闭...")
    timeout_task.cancel()
    try:
        await timeout_task
    except asyncio.CancelledError:
        pass

    if plugin_http:
        plugin_http.shutdown()
    await ws_server.stop()
    try:
        await asyncio.wait_for(agent.stop(), timeout=3)
    except (RuntimeError, asyncio.TimeoutError):
        pass  # cancel scope / 超时 — 强制跳过
    await storage.close()
    remove_pid()
    _log("守护进程已关闭")


def _notify_ready(ready_fd: int | None) -> None:
    """通知父进程 daemon 已就绪（跨平台）。"""
    # 方式 1: Unix pipe fd
    if ready_fd is not None:
        try:
            os.write(ready_fd, b"ready\n")
            os.close(ready_fd)
            return
        except OSError:
            pass

    # 方式 2: Windows 临时文件
    ready_file = os.environ.get("_REMNOTE_CHAT_READY_FILE")
    if ready_file:
        try:
            from pathlib import Path
            Path(ready_file).write_text("ready")
        except OSError:
            pass


def _log(msg: str) -> None:
    print(f"[remnote-chat] {msg}", file=sys.stderr)
