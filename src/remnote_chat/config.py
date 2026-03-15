"""配置管理 — 查找并加载 JSON 配置文件。

查找顺序：
1. $REMNOTE_CHAT_CONFIG 环境变量指定的路径
2. 从当前目录向上查找 .remnote-chat.json（到 .git 目录为止）
3. ~/.remnote-chat/config.json
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path


@dataclass
class ChatConfig:
    """remnote-chat 全局配置。"""

    ws_port: int = 3010
    plugin_port: int = 23000
    daemon_timeout_minutes: int = 30
    endpoint: str = "https://api.openai.com/v1"
    model: str = "gpt-4o"
    api_key: str = ""
    system_prompt: str = ""
    max_history_tokens: int = 8000
    summary_threshold: int = 20
    mcp_command: str = "remnote-bridge"
    mcp_args: str = "mcp"
    db_path: str = str(Path.home() / ".remnote-chat" / "chat.db")

    @classmethod
    def from_dict(cls, data: dict) -> ChatConfig:
        """从字典创建配置，忽略未知字段。"""
        known = {f.name for f in cls.__dataclass_fields__.values()}
        filtered = {k: v for k, v in data.items() if k in known}
        # 处理 camelCase → snake_case 的常见映射
        mappings = {
            "wsPort": "ws_port",
            "pluginPort": "plugin_port",
            "daemonTimeoutMinutes": "daemon_timeout_minutes",
            "apiKey": "api_key",
            "systemPrompt": "system_prompt",
            "maxHistoryTokens": "max_history_tokens",
            "summaryThreshold": "summary_threshold",
            "mpcCommand": "mcp_command",
            "mcpCommand": "mcp_command",
            "mcpArgs": "mcp_args",
            "dbPath": "db_path",
        }
        for camel, snake in mappings.items():
            if camel in data and snake not in filtered:
                filtered[snake] = data[camel]
        return cls(**filtered)


def _find_config_file() -> Path | None:
    """按优先级查找配置文件。"""
    # 1. 环境变量
    env_path = os.environ.get("REMNOTE_CHAT_CONFIG")
    if env_path:
        p = Path(env_path)
        if p.is_file():
            return p
        return None

    # 2. 向上查找 .remnote-chat.json
    current = Path.cwd()
    while True:
        candidate = current / ".remnote-chat.json"
        if candidate.is_file():
            return candidate
        # 到 .git 目录为止
        if (current / ".git").exists():
            break
        parent = current.parent
        if parent == current:
            break
        current = parent

    # 3. 全局配置
    global_config = Path.home() / ".remnote-chat" / "config.json"
    if global_config.is_file():
        return global_config

    return None


def load_config() -> ChatConfig:
    """加载配置文件，找不到则返回默认配置。"""
    path = _find_config_file()
    if path is None:
        return ChatConfig()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return ChatConfig.from_dict(data)
    except (json.JSONDecodeError, OSError) as e:
        print(f"[remnote-chat] 配置加载失败 ({path}): {e}")
        return ChatConfig()
