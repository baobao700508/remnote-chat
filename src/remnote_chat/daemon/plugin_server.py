"""轻量静态文件服务器 — 为 RemNote 提供预构建的 Plugin 文件。

使用 Python stdlib http.server，在后台线程中运行。
Plugin 文件位于 src/remnote_chat/plugin_dist/（pip install 时一起打包）。
"""

from __future__ import annotations

import sys
import threading
from functools import partial
from http.server import HTTPServer, SimpleHTTPRequestHandler
from pathlib import Path

# 预构建 Plugin 文件目录
PLUGIN_DIST = Path(__file__).resolve().parent.parent / "plugin_dist"


class _CORSHandler(SimpleHTTPRequestHandler):
    """带 CORS 头的静态文件处理器（RemNote iframe 加载需要）。"""

    def end_headers(self) -> None:
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Headers", "baggage, sentry-trace")
        self.send_header("Cache-Control", "no-cache, no-store, must-revalidate")
        self.send_header("Pragma", "no-cache")
        self.send_header("Expires", "0")
        super().end_headers()

    def log_message(self, format: str, *args: object) -> None:
        # 静默日志，避免 daemon 输出过多
        pass


def start_plugin_server(
    host: str = "127.0.0.1",
    port: int = 23000,
    directory: Path | None = None,
) -> HTTPServer | None:
    """在后台线程启动 Plugin 静态文件服务器。

    Returns:
        HTTPServer 实例，或 None（如果 plugin_dist 不存在）。
    """
    dist_dir = directory or PLUGIN_DIST
    if not dist_dir.is_dir():
        print(
            f"[remnote-chat] Plugin 文件不存在 ({dist_dir})，跳过静态文件服务",
            file=sys.stderr,
        )
        return None

    handler = partial(_CORSHandler, directory=str(dist_dir))
    server = HTTPServer((host, port), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True, name="plugin-server")
    thread.start()
    print(
        f"[remnote-chat] Plugin 文件服务已启动: http://{host}:{port}",
        file=sys.stderr,
    )
    return server
