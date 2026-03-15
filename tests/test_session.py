"""SessionManager 单元测试。"""

from pathlib import Path

import pytest

from remnote_chat.core.session import SessionManager
from remnote_chat.core.storage import ChatStorage


@pytest.fixture
async def session_mgr(tmp_path: Path):
    storage = ChatStorage(tmp_path / "test.db")
    await storage.open()
    mgr = SessionManager(storage, max_cached=5)
    yield mgr
    await storage.close()


async def test_create_session(session_mgr: SessionManager):
    active = await session_mgr.create_session("Test")
    assert active.info.title == "Test"
    assert active.messages == []


async def test_get_or_load(session_mgr: SessionManager):
    active = await session_mgr.create_session("Test")
    sid = active.info.id

    # 从内存缓存获取
    loaded = await session_mgr.get_or_load(sid)
    assert loaded is not None
    assert loaded.info.id == sid

    # 清除缓存后从 DB 加载
    session_mgr._active.clear()
    loaded = await session_mgr.get_or_load(sid)
    assert loaded is not None
    assert loaded.info.title == "Test"


async def test_get_or_load_nonexistent(session_mgr: SessionManager):
    assert await session_mgr.get_or_load("nonexistent") is None


async def test_add_message(session_mgr: SessionManager):
    active = await session_mgr.create_session()
    msg = await session_mgr.add_message(active.info.id, "user", "Hello")
    assert msg.role == "user"
    assert msg.content == "Hello"
    assert len(active.messages) == 1


async def test_list_sessions(session_mgr: SessionManager):
    await session_mgr.create_session("A")
    await session_mgr.create_session("B")
    sessions = await session_mgr.list_sessions()
    assert len(sessions) == 2


async def test_delete_session(session_mgr: SessionManager):
    active = await session_mgr.create_session()
    assert await session_mgr.delete_session(active.info.id)
    assert active.info.id not in session_mgr._active


async def test_update_title(session_mgr: SessionManager):
    active = await session_mgr.create_session("Old")
    await session_mgr.update_title(active.info.id, "New")
    assert active.info.title == "New"


async def test_update_summary(session_mgr: SessionManager):
    active = await session_mgr.create_session()
    await session_mgr.update_summary(active.info.id, "Summary text")
    assert active.info.summary == "Summary text"


async def test_lru_eviction(session_mgr: SessionManager):
    # max_cached=5, 创建 7 个会话
    ids = []
    for i in range(7):
        active = await session_mgr.create_session(f"Session {i}")
        ids.append(active.info.id)

    # 应该只保留 5 个
    assert len(session_mgr._active) == 5
    # 最旧的 2 个被驱逐
    assert ids[0] not in session_mgr._active
    assert ids[1] not in session_mgr._active
    # 但仍可从 DB 加载
    loaded = await session_mgr.get_or_load(ids[0])
    assert loaded is not None
