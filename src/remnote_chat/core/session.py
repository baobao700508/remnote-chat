"""会话管理器 — 协调 storage + context，管理活跃会话。

职责：
- 会话 CRUD（创建/列表/删除/加载）
- 消息追加与历史查询
- 标题自动生成
- 摘要更新
- 内存中活跃会话缓存（LRU 驱逐）
"""

from __future__ import annotations

from ..models import ActiveSession, Message, SessionInfo
from .storage import ChatStorage


class SessionManager:
    """高级会话操作，底层由 ChatStorage 支撑。"""

    def __init__(self, storage: ChatStorage, max_cached: int = 20) -> None:
        self._storage = storage
        self._max_cached = max_cached
        self._active: dict[str, ActiveSession] = {}

    @property
    def storage(self) -> ChatStorage:
        return self._storage

    async def create_session(self, title: str = "New Chat") -> ActiveSession:
        info = await self._storage.create_session(title)
        active = ActiveSession(info=info, messages=[])
        self._active[info.id] = active
        self._evict_if_needed()
        return active

    async def get_or_load(self, session_id: str) -> ActiveSession | None:
        """获取活跃会话；如不在内存中则从 DB 加载。"""
        if session_id in self._active:
            return self._active[session_id]

        info = await self._storage.get_session(session_id)
        if info is None:
            return None

        messages = await self._storage.get_messages(session_id)
        active = ActiveSession(info=info, messages=messages)
        self._active[session_id] = active
        self._evict_if_needed()
        return active

    async def add_message(
        self, session_id: str, role: str, content: str
    ) -> Message:
        msg = await self._storage.add_message(session_id, role, content)
        if session_id in self._active:
            self._active[session_id].messages.append(msg)
            self._active[session_id].info.message_count += 1
        return msg

    async def list_sessions(self, limit: int = 50) -> list[SessionInfo]:
        return await self._storage.list_sessions(limit)

    async def delete_session(self, session_id: str) -> bool:
        self._active.pop(session_id, None)
        return await self._storage.delete_session(session_id)

    async def get_history(
        self, session_id: str, limit: int | None = None
    ) -> list[Message]:
        return await self._storage.get_messages(session_id, limit)

    async def update_title(self, session_id: str, title: str) -> None:
        await self._storage.update_session_title(session_id, title)
        if session_id in self._active:
            self._active[session_id].info.title = title

    async def update_summary(self, session_id: str, summary: str) -> None:
        await self._storage.update_session_summary(session_id, summary)
        if session_id in self._active:
            self._active[session_id].info.summary = summary

    def _evict_if_needed(self) -> None:
        """LRU 驱逐：保持内存中缓存的会话数不超过上限。"""
        if len(self._active) <= self._max_cached:
            return
        # 按 updated_at 升序排列，驱逐最旧的
        candidates = sorted(
            self._active.items(), key=lambda x: x[1].info.updated_at
        )
        to_remove = len(self._active) - self._max_cached
        for sid, _ in candidates[:to_remove]:
            del self._active[sid]
