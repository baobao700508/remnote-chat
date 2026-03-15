"""PID 文件管理 — 守护进程存活检查。

PID 文件位置: ~/.remnote-chat/daemon.pid
"""

from __future__ import annotations

import os
import signal
from pathlib import Path

PID_DIR = Path.home() / ".remnote-chat"
PID_FILE = PID_DIR / "daemon.pid"


def write_pid(pid: int | None = None) -> None:
    """写入当前进程（或指定）PID 到文件。"""
    PID_DIR.mkdir(parents=True, exist_ok=True)
    PID_FILE.write_text(str(pid or os.getpid()))


def read_pid() -> int | None:
    """读取 PID 文件，不存在或无效则返回 None。"""
    try:
        return int(PID_FILE.read_text().strip())
    except (FileNotFoundError, ValueError):
        return None


def remove_pid() -> None:
    """删除 PID 文件。"""
    try:
        PID_FILE.unlink()
    except FileNotFoundError:
        pass


def is_process_alive(pid: int) -> bool:
    """检查进程是否存活（signal 0）。"""
    try:
        os.kill(pid, 0)
        return True
    except (OSError, ProcessLookupError):
        return False


def check_daemon() -> int | None:
    """检查守护进程是否在运行，返回 PID 或 None。"""
    pid = read_pid()
    if pid is None:
        return None
    if is_process_alive(pid):
        return pid
    # 进程已死，清理残留 PID 文件
    remove_pid()
    return None
