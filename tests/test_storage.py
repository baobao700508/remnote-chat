"""ChatStorage 单元测试。"""

import asyncio
import tempfile
from pathlib import Path

import pytest

from remnote_chat.core.storage import ChatStorage


@pytest.fixture
async def storage(tmp_path: Path):
    db_path = tmp_path / "test.db"
    s = ChatStorage(db_path)
    await s.open()
    yield s
    await s.close()


async def test_create_and_get_session(storage: ChatStorage):
    info = await storage.create_session("Test Session")
    assert info.title == "Test Session"
    assert info.message_count == 0

    loaded = await storage.get_session(info.id)
    assert loaded is not None
    assert loaded.id == info.id
    assert loaded.title == "Test Session"


async def test_list_sessions(storage: ChatStorage):
    await storage.create_session("First")
    await storage.create_session("Second")

    sessions = await storage.list_sessions()
    assert len(sessions) == 2
    # 按 updated_at DESC 排序，最新在前
    assert sessions[0].title == "Second"


async def test_delete_session(storage: ChatStorage):
    info = await storage.create_session("To Delete")
    assert await storage.delete_session(info.id)
    assert await storage.get_session(info.id) is None
    assert not await storage.delete_session("nonexistent")


async def test_add_and_get_messages(storage: ChatStorage):
    session = await storage.create_session()
    await storage.add_message(session.id, "user", "Hello")
    await storage.add_message(session.id, "assistant", "Hi there")

    messages = await storage.get_messages(session.id)
    assert len(messages) == 2
    assert messages[0].role == "user"
    assert messages[0].content == "Hello"
    assert messages[1].role == "assistant"


async def test_get_messages_with_limit(storage: ChatStorage):
    session = await storage.create_session()
    for i in range(5):
        await storage.add_message(session.id, "user", f"msg {i}")

    messages = await storage.get_messages(session.id, limit=3)
    assert len(messages) == 3


async def test_cascade_delete(storage: ChatStorage):
    session = await storage.create_session()
    await storage.add_message(session.id, "user", "Hello")
    await storage.delete_session(session.id)

    messages = await storage.get_messages(session.id)
    assert len(messages) == 0


async def test_update_title_and_summary(storage: ChatStorage):
    session = await storage.create_session("Old Title")
    await storage.update_session_title(session.id, "New Title")
    await storage.update_session_summary(session.id, "Some summary")

    loaded = await storage.get_session(session.id)
    assert loaded is not None
    assert loaded.title == "New Title"
    assert loaded.summary == "Some summary"


async def test_message_count(storage: ChatStorage):
    session = await storage.create_session()
    await storage.add_message(session.id, "user", "one")
    await storage.add_message(session.id, "assistant", "two")

    count = await storage.get_message_count(session.id)
    assert count == 2

    loaded = await storage.get_session(session.id)
    assert loaded is not None
    assert loaded.message_count == 2
