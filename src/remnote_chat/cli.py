"""CLI 入口 — connect / disconnect / status 子命令。

用法：
    remnote-chat connect      启动守护进程
    remnote-chat disconnect   停止守护进程
    remnote-chat status       查看守护进程状态
"""

from __future__ import annotations

import argparse
import os
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

from .config import load_config
from .pid import check_daemon, read_pid, remove_pid, is_process_alive

# remnote-bridge npm 包名
_BRIDGE_NPM_PACKAGE = "remnote-bridge"


def main() -> None:
    parser = argparse.ArgumentParser(
        prog="remnote-chat",
        description="RemNote AI Chat — 守护进程管理",
    )
    sub = parser.add_subparsers(dest="command")

    # connect
    connect_parser = sub.add_parser("connect", help="启动守护进程")
    connect_parser.add_argument("--port", type=int, help="WS 端口（覆盖配置）")
    connect_parser.add_argument("--timeout", type=int, help="超时分钟数（覆盖配置）")

    # disconnect
    sub.add_parser("disconnect", help="停止守护进程")

    # status
    sub.add_parser("status", help="查看守护进程状态")

    args = parser.parse_args()

    if args.command == "connect":
        _connect(args)
    elif args.command == "disconnect":
        _disconnect()
    elif args.command == "status":
        _status()
    else:
        parser.print_help()
        sys.exit(1)


def _connect(args: argparse.Namespace) -> None:
    """启动守护进程。"""
    # 确保 remnote-bridge 可用
    _ensure_bridge()

    # 检查是否已在运行
    existing = check_daemon()
    if existing:
        print(f"[remnote-chat] 守护进程已在运行 (PID={existing})")
        return

    config = load_config()
    if args.port:
        config.ws_port = args.port
    if args.timeout:
        config.daemon_timeout_minutes = args.timeout

    if not config.api_key:
        print("[remnote-chat] 错误: 未配置 api_key", file=sys.stderr)
        print("[remnote-chat] 请创建配置文件 ~/.remnote-chat/config.json 或 .remnote-chat.json", file=sys.stderr)
        sys.exit(1)

    # 确保目录存在
    log_dir = os.path.expanduser("~/.remnote-chat")
    os.makedirs(log_dir, exist_ok=True)

    log_path = Path(os.path.expanduser("~/.remnote-chat/daemon.log"))

    if sys.platform == "win32":
        _connect_win32(config, log_path)
    else:
        _connect_unix(config, log_path)


def _connect_unix(config, log_path: Path) -> None:
    """Unix: 用 pipe + select 等待 ready。"""
    import select as _select

    read_fd, write_fd = os.pipe()

    env = os.environ.copy()
    env["_REMNOTE_CHAT_READY_FD"] = str(write_fd)
    env["_REMNOTE_CHAT_CONFIG_JSON"] = _config_to_json(config)

    log_fp = open(log_path, "a", encoding="utf-8", buffering=1)
    proc = subprocess.Popen(
        [sys.executable, "-m", "remnote_chat", "--daemon"],
        start_new_session=True,
        stdin=subprocess.DEVNULL,
        stdout=log_fp,
        stderr=log_fp,
        pass_fds=(write_fd,),
        env=env,
    )
    log_fp.close()
    os.close(write_fd)

    print(f"[remnote-chat] 正在启动守护进程 (PID={proc.pid})...")
    ready = False
    deadline = time.time() + 30
    while time.time() < deadline:
        remaining = deadline - time.time()
        r, _, _ = _select.select([read_fd], [], [], min(remaining, 1.0))
        if r:
            data = os.read(read_fd, 64)
            if b"ready" in data:
                ready = True
                break
        if proc.poll() is not None:
            break
    os.close(read_fd)

    _report_connect(ready, proc.pid, config, log_path)


def _connect_win32(config, log_path: Path) -> None:
    """Windows: 用临时文件轮询等待 ready（无 pipe/select/pass_fds）。"""
    import tempfile

    # 创建临时文件作为 ready 信号
    ready_file = Path(tempfile.mktemp(prefix="remnote_chat_ready_", suffix=".flag"))

    env = os.environ.copy()
    env["_REMNOTE_CHAT_READY_FILE"] = str(ready_file)
    env["_REMNOTE_CHAT_CONFIG_JSON"] = _config_to_json(config)

    log_fp = open(log_path, "a", encoding="utf-8", buffering=1)
    proc = subprocess.Popen(
        [sys.executable, "-m", "remnote_chat", "--daemon"],
        creationflags=subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.DETACHED_PROCESS,
        stdin=subprocess.DEVNULL,
        stdout=log_fp,
        stderr=log_fp,
        env=env,
    )
    log_fp.close()

    print(f"[remnote-chat] 正在启动守护进程 (PID={proc.pid})...")
    ready = False
    deadline = time.time() + 30
    while time.time() < deadline:
        if ready_file.exists():
            ready = True
            break
        if proc.poll() is not None:
            break
        time.sleep(0.5)

    # 清理临时文件
    try:
        ready_file.unlink(missing_ok=True)
    except OSError:
        pass

    _report_connect(ready, proc.pid, config, log_path)


def _report_connect(ready: bool, pid: int, config, log_path: Path) -> None:
    """输出 connect 结果。"""
    if ready:
        print(f"[remnote-chat] 守护进程已启动 (PID={pid})")
        print(f"[remnote-chat] WS Server: ws://127.0.0.1:{config.ws_port}")
        print(f"[remnote-chat] Plugin UI: http://127.0.0.1:{config.plugin_port}")
        print(f"[remnote-chat] 在 RemNote 中添加本地插件 → http://127.0.0.1:{config.plugin_port}")
    else:
        print("[remnote-chat] 守护进程启动超时或失败", file=sys.stderr)
        print("[remnote-chat] 查看日志: ~/.remnote-chat/daemon.log", file=sys.stderr)
        tail = _tail_log(log_path, lines=30)
        if tail:
            print("[remnote-chat] 最近日志：", file=sys.stderr)
            print(tail, file=sys.stderr)
        sys.exit(1)


def _disconnect() -> None:
    """停止守护进程。"""
    pid = read_pid()
    if pid is None:
        print("[remnote-chat] 守护进程未在运行")
        return

    if not is_process_alive(pid):
        print("[remnote-chat] 守护进程已不存在，清理 PID 文件")
        remove_pid()
        return

    print(f"[remnote-chat] 正在停止守护进程 (PID={pid})...")
    _terminate_process(pid)

    # 轮询等待退出（10s）
    for _ in range(100):
        if not is_process_alive(pid):
            remove_pid()
            print("[remnote-chat] 守护进程已停止")
            return
        time.sleep(0.1)

    # 强制杀死
    print("[remnote-chat] 优雅关闭超时，强制终止...")
    _kill_process(pid)
    remove_pid()
    print("[remnote-chat] 守护进程已强制终止")


def _terminate_process(pid: int) -> None:
    """优雅终止进程（跨平台）。"""
    if sys.platform == "win32":
        # Windows: CTRL_BREAK_EVENT 可被 signal handler 捕获
        try:
            os.kill(pid, signal.CTRL_BREAK_EVENT)
        except OSError:
            # 进程不在同一 console group，回退到 taskkill
            subprocess.run(
                ["taskkill", "/PID", str(pid)],
                capture_output=True,
            )
    else:
        os.kill(pid, signal.SIGTERM)


def _kill_process(pid: int) -> None:
    """强制杀死进程（跨平台）。"""
    try:
        if sys.platform == "win32":
            subprocess.run(
                ["taskkill", "/F", "/PID", str(pid)],
                capture_output=True,
            )
        else:
            os.kill(pid, signal.SIGKILL)
    except (ProcessLookupError, OSError):
        pass


def _status() -> None:
    """查看守护进程状态。"""
    pid = check_daemon()
    if pid:
        config = load_config()
        print(f"[remnote-chat] 守护进程运行中 (PID={pid})")
        print(f"[remnote-chat] WS Server: ws://127.0.0.1:{config.ws_port}")
        print(f"[remnote-chat] Plugin UI: http://127.0.0.1:{config.plugin_port}")
    else:
        print("[remnote-chat] 守护进程未在运行")


def _ensure_bridge() -> None:
    """确保 remnote-bridge 命令可用，不存在则自动通过 npm 安装。"""
    if shutil.which(_BRIDGE_NPM_PACKAGE):
        return

    print(f"[remnote-chat] 未检测到 {_BRIDGE_NPM_PACKAGE}，尝试自动安装...")

    # 检查 Node.js / npm
    npm = shutil.which("npm")
    if not npm:
        if not shutil.which("node"):
            print(
                f"[remnote-chat] 错误: 未找到 Node.js。\n"
                f"[remnote-chat] {_BRIDGE_NPM_PACKAGE} 是 npm 包，需要 Node.js 运行环境。\n"
                f"[remnote-chat] 请先安装 Node.js: https://nodejs.org",
                file=sys.stderr,
            )
        else:
            print(
                f"[remnote-chat] 错误: 找到 node 但未找到 npm，请检查 Node.js 安装。",
                file=sys.stderr,
            )
        sys.exit(1)

    # 执行 npm install -g
    # Windows 上 npm 是 .cmd 文件，需要 shell=True 才能执行
    cmd = [npm, "install", "-g", _BRIDGE_NPM_PACKAGE]
    print(f"[remnote-chat] 执行: {' '.join(cmd)}")
    result = subprocess.run(cmd, capture_output=True, text=True, shell=(sys.platform == "win32"))

    if result.returncode != 0:
        stderr = result.stderr.strip()
        # 权限问题提示
        if "EACCES" in stderr or "permission" in stderr.lower():
            print(
                f"[remnote-chat] npm 全局安装权限不足，请手动执行:\n"
                f"  sudo npm install -g {_BRIDGE_NPM_PACKAGE}\n"
                f"[remnote-chat] 或使用 nvm 管理 Node.js 以避免权限问题。",
                file=sys.stderr,
            )
        else:
            print(
                f"[remnote-chat] npm install 失败:\n{stderr}",
                file=sys.stderr,
            )
        sys.exit(1)

    # 验证安装成功
    if not shutil.which(_BRIDGE_NPM_PACKAGE):
        print(
            f"[remnote-chat] npm install 完成但 {_BRIDGE_NPM_PACKAGE} 仍不在 PATH 中。\n"
            f"[remnote-chat] 请检查 npm 全局 bin 目录是否在 PATH 中:\n"
            f"  npm config get prefix",
            file=sys.stderr,
        )
        sys.exit(1)

    print(f"[remnote-chat] {_BRIDGE_NPM_PACKAGE} 安装成功")


def _config_to_json(config) -> str:
    """将配置序列化为 JSON 字符串（通过环境变量传递给子进程）。"""
    import json
    from dataclasses import asdict
    return json.dumps(asdict(config))


def _tail_log(path: Path, lines: int = 30) -> str:
    try:
        content = path.read_text(encoding="utf-8")
    except OSError:
        return ""
    return "\n".join(content.splitlines()[-lines:])
