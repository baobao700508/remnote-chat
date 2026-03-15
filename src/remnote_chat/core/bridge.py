"""BridgeManager — remnote-bridge 生命周期管理。

职责：
- 健康检查、自动连接、ready 状态缓存
- 后台监控循环 monitor_loop()
- 焦点上下文获取
- 仅使用 remnote-bridge 标准模式，不允许 headless
"""

from __future__ import annotations

import asyncio
import json
import sys
from collections.abc import Awaitable, Callable
from dataclasses import dataclass


@dataclass
class BridgeStatus:
    """remnote-bridge 连接状态。"""

    ok: bool
    daemon_running: bool = False
    plugin_connected: bool = False
    sdk_ready: bool = False
    headless: bool = False
    error: str | None = None


@dataclass
class FocusContext:
    """用户当前焦点上下文。"""

    outline: str = ""
    error: str | None = None


class BridgeManager:
    """管理 remnote-bridge 连接状态与生命周期。"""

    def __init__(self) -> None:
        self._ready: bool = False
        self._last_plugin_url: str | None = None

    @property
    def ready(self) -> bool:
        return self._ready

    def reset(self) -> None:
        """重置就绪状态（新连接时调用）。"""
        self._ready = False

    def _log(self, msg: str) -> None:
        print(f"[remnote-chat:bridge] {msg}", file=sys.stderr)

    def _plugin_hint(self) -> str:
        if self._last_plugin_url:
            return f"请在 RemNote 中单独加载 remnote-bridge 插件：{self._last_plugin_url}"
        return (
            "请在 RemNote 中单独加载 remnote-bridge 插件。"
            "注意：这不是当前的 AI Chat 插件。"
        )

    @staticmethod
    def _derive_status_error(result: dict) -> str | None:
        error = result.get("error")
        if isinstance(error, str) and error.strip():
            return error

        daemon = result.get("daemon", {})
        plugin = result.get("plugin", {})
        sdk = result.get("sdk", {})
        headless = result.get("headless") is not None

        daemon_running = bool(daemon.get("running", False))
        plugin_connected = bool(plugin.get("connected", False))
        sdk_ready = bool(sdk.get("ready", False))

        if not daemon_running:
            return None
        if headless:
            return "检测到 remnote-bridge 正在 headless 模式运行，但本项目禁止 headless。"
        if not plugin_connected:
            return "等待独立的 remnote-bridge 插件连接。"
        if not sdk_ready:
            return "remnote-bridge 插件已连接，等待 RemNote SDK 就绪..."
        return None

    async def _run_bridge_cmd(self, *args: str, timeout: float = 30) -> dict | None:
        """执行 remnote-bridge CLI 命令，返回 JSON 结果。"""
        cmd = ["remnote-bridge", "--json", *args]
        try:
            self._log(f"执行命令: {' '.join(cmd)}")
            proc = await asyncio.create_subprocess_exec(
                *cmd,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=timeout)

            stderr_text = stderr.decode("utf-8", errors="replace").strip()
            if stderr_text:
                self._log(f"命令 stderr: {stderr_text}")

            output = stdout.decode("utf-8").strip()
            if not output:
                self._log("命令无输出")
                return None

            result = json.loads(output)
            self._log(
                "命令结果 "
                f"ok={result.get('ok')} command={result.get('command')} "
                f"error={result.get('error')!r}"
            )
            return result
        except asyncio.TimeoutError:
            self._log(f"命令超时: {' '.join(cmd)}")
            try:
                proc.kill()  # type: ignore[possibly-undefined]
            except Exception:
                pass
            return None
        except (json.JSONDecodeError, OSError) as e:
            self._log(f"命令失败: {' '.join(cmd)} — {e}")
            return None

    async def check_health(self) -> BridgeStatus:
        """检查 remnote-bridge 健康状态。"""
        result = await self._run_bridge_cmd("health")
        if result is None:
            return BridgeStatus(ok=False, error="health 命令执行失败")

        daemon = result.get("daemon", {})
        plugin = result.get("plugin", {})
        sdk = result.get("sdk", {})
        headless = result.get("headless") is not None

        return BridgeStatus(
            ok=result.get("ok", False),
            daemon_running=daemon.get("running", False),
            plugin_connected=plugin.get("connected", False),
            sdk_ready=sdk.get("ready", False),
            headless=headless,
            error=self._derive_status_error(result),
        )

    async def connect(self) -> bool:
        """启动 remnote-bridge 标准模式。"""
        self._log("正在连接 remnote-bridge（标准模式）...")
        result = await self._run_bridge_cmd("connect", timeout=60)
        if result is None:
            return False

        ok = result.get("ok", False)
        if ok:
            plugin_port = result.get("devServerPort")
            self._last_plugin_url = (
                f"http://localhost:{plugin_port}"
                if isinstance(plugin_port, int)
                else None
            )
            self._log(
                "remnote-bridge 已连接 "
                f"(PID={result.get('pid', '?')}, instance={result.get('instance', '?')}, "
                f"plugin_url={self._last_plugin_url or 'unknown'})"
            )
        else:
            self._log(f"remnote-bridge 连接失败: {result.get('error', '未知错误')}")
        return ok

    async def disconnect(self) -> bool:
        """断开 remnote-bridge。"""
        self._log("正在断开 remnote-bridge...")
        result = await self._run_bridge_cmd("disconnect", timeout=20)
        if result is None:
            return False

        ok = result.get("ok", False)
        if ok:
            forced = result.get("forced", False)
            self._log(f"remnote-bridge 已断开 ({'强制' if forced else '正常'})")
        return ok

    async def ensure_ready(self) -> BridgeStatus:
        """确保 remnote-bridge 以标准模式运行。"""
        status = await self.check_health()

        if status.ok and not status.headless:
            return status

        if status.daemon_running and status.headless:
            self._log("检测到 headless 模式，但项目禁止 headless，正在切换为标准模式...")
            await self.disconnect()
            for _ in range(15):
                await asyncio.sleep(0.2)
                check = await self.check_health()
                if not check.daemon_running:
                    break

        if not status.daemon_running or status.headless:
            ok = await self.connect()
            if not ok:
                return BridgeStatus(ok=False, error="remnote-bridge 连接失败")

            for _ in range(30):
                await asyncio.sleep(0.5)
                status = await self.check_health()
                if status.ok and not status.headless:
                    return status

            if status.daemon_running:
                self._log("remnote-bridge 已启动但 Plugin/SDK 未就绪，继续尝试...")
                return status
            return BridgeStatus(ok=False, error="remnote-bridge 启动超时")

        if status.daemon_running and not status.ok:
            self._log(
                "remnote-bridge daemon 在运行但不健康: "
                f"plugin={status.plugin_connected} sdk={status.sdk_ready} "
                f"headless={status.headless} detail={status.error!r}"
            )
            return status

        return status

    async def ensure_ready_with_progress(
        self,
        on_progress: Callable[[str], Awaitable[None]] | None = None,
    ) -> BridgeStatus:
        """确保 remnote-bridge 以标准模式运行，带进度回调。"""

        async def _push(msg: str) -> None:
            if on_progress:
                await on_progress(msg)

        await _push("正在检查 remnote-bridge 标准模式状态...")
        status = await self.check_health()

        if status.ok and not status.headless:
            return status

        if status.daemon_running and status.headless:
            await _push("检测到 headless 模式，但本项目禁止 headless，正在切换为标准模式...")
            self._log("检测到 headless 模式，但项目禁止 headless，正在切换为标准模式...")
            await self.disconnect()
            for _ in range(15):
                await asyncio.sleep(0.2)
                check = await self.check_health()
                if not check.daemon_running:
                    break

        if not status.daemon_running or status.headless:
            await _push("正在启动 remnote-bridge（标准模式）...")
            ok = await self.connect()
            if not ok:
                return BridgeStatus(ok=False, error="remnote-bridge 连接失败")

            await _push(
                "等待独立的 remnote-bridge 插件连接..."
                f"{self._plugin_hint()}"
            )
            for _ in range(30):
                await asyncio.sleep(0.5)
                status = await self.check_health()
                if not status.plugin_connected:
                    await _push(status.error or "等待 remnote-bridge 插件连接...")
                elif not status.sdk_ready:
                    await _push(status.error or "等待 RemNote SDK 就绪...")
                if status.ok and not status.headless:
                    return status

            if status.daemon_running:
                self._log("remnote-bridge 已启动但 Plugin/SDK 未就绪，继续尝试...")
                return status
            return BridgeStatus(ok=False, error="remnote-bridge 启动超时")

        if status.daemon_running and not status.ok:
            await _push(status.error or "等待 remnote-bridge 就绪...")
            self._log(
                "remnote-bridge daemon 在运行但不健康: "
                f"plugin={status.plugin_connected} sdk={status.sdk_ready} "
                f"headless={status.headless} detail={status.error!r}"
            )
            return status

        return status

    async def get_focus_context(self) -> FocusContext:
        """获取用户当前所在页面的文档上下文。"""
        result = await self._run_bridge_cmd(
            "read-context",
            '{"mode":"page","depth":3,"maxNodes":200}',
            timeout=10,
        )
        if result is None:
            return FocusContext(error="read-context 命令执行失败")

        if not result.get("ok", False):
            return FocusContext(error=result.get("error", "未知错误"))

        data = result.get("data", {})
        outline = data.get("outline", "")
        if not outline and isinstance(data, str):
            outline = data

        return FocusContext(outline=outline)

    async def monitor_loop(
        self,
        on_status_change: Callable[[str, str], Awaitable[None]],
    ) -> None:
        """后台持续监控 bridge 状态，自动重连，推送状态变化。

        on_status_change(status, message) — status: 'checking'|'connected'
        """
        try:
            while True:
                if not self._ready:
                    async def on_progress(msg: str) -> None:
                        await on_status_change("checking", msg)

                    await on_status_change("checking", "正在检查 remnote-bridge 状态...")
                    status = await self.ensure_ready_with_progress(on_progress)

                    if status.ok:
                        self._ready = True
                        await on_status_change("connected", "")
                        self._log("Bridge 监控: 已就绪")
                    else:
                        detail = status.error or "等待连接..."
                        await on_status_change("checking", detail)
                        self._log(f"Bridge 监控: 未就绪 — {detail}")

                    if not self._ready:
                        await asyncio.sleep(5)
                else:
                    await asyncio.sleep(30)
                    health = await self.check_health()
                    if not health.ok:
                        self._ready = False
                        detail = health.error or "连接中断"
                        await on_status_change("checking", detail)
                        self._log(f"Bridge 监控: 连接中断 — {detail}")
        except asyncio.CancelledError:
            pass
