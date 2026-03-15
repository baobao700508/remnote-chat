"""Entry point: python -m remnote_chat

正常模式: 转到 CLI (connect/disconnect/status)
守护进程模式: --daemon 内部标志，由 cli.py connect 子命令启动
"""

from __future__ import annotations

import sys


def _run_daemon() -> None:
    """守护进程内部入口。"""
    import asyncio
    import json
    import os

    from .config import ChatConfig
    from .daemon.main import run_daemon

    # 从环境变量读取配置
    config_json = os.environ.get("_REMNOTE_CHAT_CONFIG_JSON", "")
    if config_json:
        config = ChatConfig.from_dict(json.loads(config_json))
    else:
        from .config import load_config
        config = load_config()

    ready_fd_str = os.environ.get("_REMNOTE_CHAT_READY_FD")
    ready_fd = int(ready_fd_str) if ready_fd_str else None

    asyncio.run(run_daemon(config, ready_fd=ready_fd))


if "--daemon" in sys.argv:
    _run_daemon()
else:
    from .cli import main
    main()
