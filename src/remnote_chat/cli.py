"""CLI 入口 — connect / disconnect / status 子命令。

用法：
    remnote-chat connect      启动守护进程
    remnote-chat disconnect   停止守护进程
    remnote-chat status       查看守护进程状态
"""

from __future__ import annotations

import argparse
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

from .config import load_config
from .pid import check_daemon, read_pid, remove_pid, is_process_alive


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

    # 创建 pipe 用于等待 ready
    read_fd, write_fd = os.pipe()

    # 启动守护进程子进程
    env = os.environ.copy()
    env["_REMNOTE_CHAT_READY_FD"] = str(write_fd)
    env["_REMNOTE_CHAT_CONFIG_JSON"] = _config_to_json(config)

    log_path = Path(os.path.expanduser("~/.remnote-chat/daemon.log"))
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

    # 父进程关闭写端
    os.close(write_fd)

    # 等待 ready 信号（30s 超时）
    print(f"[remnote-chat] 正在启动守护进程 (PID={proc.pid})...")
    import select
    ready = False
    deadline = time.time() + 30
    while time.time() < deadline:
        remaining = deadline - time.time()
        r, _, _ = select.select([read_fd], [], [], min(remaining, 1.0))
        if r:
            data = os.read(read_fd, 64)
            if b"ready" in data:
                ready = True
                break
        # 检查子进程是否意外退出
        if proc.poll() is not None:
            break

    os.close(read_fd)

    if ready:
        print(f"[remnote-chat] 守护进程已启动 (PID={proc.pid})")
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
    os.kill(pid, signal.SIGTERM)

    # 轮询等待退出（10s）
    for _ in range(100):
        if not is_process_alive(pid):
            remove_pid()
            print("[remnote-chat] 守护进程已停止")
            return
        time.sleep(0.1)

    # 强制杀死
    print("[remnote-chat] SIGTERM 超时，发送 SIGKILL...")
    try:
        os.kill(pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    remove_pid()
    print("[remnote-chat] 守护进程已强制终止")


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
