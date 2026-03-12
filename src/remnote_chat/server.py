"""FastAPI HTTP 服务器 — SSE 流式聊天 + 会话管理 REST API。

由 remnote-bridge daemon 作为子进程启动。
通过 HTTP（daemon 代理 WS ↔ HTTP）与前端通信。

启动方式：
    remnote-chat --port 3005 --db-path ~/.remnote-chat/chat.db

环境变量（由 daemon 设置）：
    REMNOTE_CHAT_ENDPOINT       — OpenAI 兼容 API 地址
    REMNOTE_CHAT_MODEL          — 模型名称
    REMNOTE_CHAT_API_KEY        — API 密钥
    REMNOTE_CHAT_SYSTEM_PROMPT  — 自定义 system prompt（可选）
    REMNOTE_CHAT_MAX_HISTORY    — 最大上下文 token 数（默认 8000）
    REMNOTE_CHAT_SUMMARY_THRESHOLD — 触发摘要的消息数阈值（默认 20）
    REMNOTE_CHAT_MCP_COMMAND    — MCP server 命令（默认 remnote-bridge）
    REMNOTE_CHAT_MCP_ARGS       — MCP server 参数（默认 mcp）
    REMNOTE_CHAT_DB_PATH        — SQLite 数据库路径
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from contextlib import asynccontextmanager
from pathlib import Path

import uvicorn
from fastapi import FastAPI, HTTPException
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

from .agent import ChatAgent, create_agent_from_env
from .context import ContextManager
from .session import SessionManager
from .storage import ChatStorage

# ── Request / Response schemas ──


class ChatRequest(BaseModel):
    session_id: str
    message: str


class CreateSessionRequest(BaseModel):
    title: str = "New Chat"


class RenameSessionRequest(BaseModel):
    title: str


# ── Global state ──

_agent: ChatAgent | None = None
_session_mgr: SessionManager | None = None
_context_mgr: ContextManager | None = None
_storage: ChatStorage | None = None


def _default_db_path() -> str:
    return str(Path.home() / ".remnote-chat" / "chat.db")


@asynccontextmanager
async def lifespan(app: FastAPI):
    """管理 agent + storage 的启停。"""
    global _agent, _session_mgr, _context_mgr, _storage

    db_path = os.environ.get("REMNOTE_CHAT_DB_PATH", _default_db_path())
    max_tokens = int(os.environ.get("REMNOTE_CHAT_MAX_HISTORY", "8000"))
    summary_threshold = int(
        os.environ.get("REMNOTE_CHAT_SUMMARY_THRESHOLD", "20")
    )
    system_prompt = os.environ.get("REMNOTE_CHAT_SYSTEM_PROMPT", "")

    _storage = ChatStorage(db_path)
    await _storage.open()

    _session_mgr = SessionManager(_storage)

    _agent = create_agent_from_env()
    await _agent.start()

    from .agent import DEFAULT_SYSTEM_PROMPT

    prompt = system_prompt if system_prompt else DEFAULT_SYSTEM_PROMPT
    _context_mgr = ContextManager(
        system_prompt=prompt,
        max_history_tokens=max_tokens,
        summary_threshold=summary_threshold,
    )

    yield

    if _agent:
        await _agent.stop()
    if _storage:
        await _storage.close()


app = FastAPI(title="RemNote Chat", lifespan=lifespan)


# ── Health ──


@app.get("/health")
async def health():
    return {"status": "ok", "agent_ready": _agent is not None}


# ── Chat (SSE streaming) ──


@app.post("/chat")
async def chat(req: ChatRequest):
    """流式聊天响应（SSE）。"""
    if not _agent or not _session_mgr or not _context_mgr:
        raise HTTPException(503, "服务未就绪")

    session = await _session_mgr.get_or_load(req.session_id)
    if session is None:
        raise HTTPException(404, "会话不存在")

    # 存储用户消息
    await _session_mgr.add_message(req.session_id, "user", req.message)

    # 重新加载以获取最新消息
    session = await _session_mgr.get_or_load(req.session_id)
    if session is None:
        raise HTTPException(404, "会话不存在")

    # 准备上下文
    prepared = _context_mgr.prepare_messages(
        session.messages, existing_summary=session.info.summary
    )

    async def event_stream():
        full_response = ""

        # 构建历史（过滤 system prompt，agent 自带）
        history_for_agent = [
            m
            for m in prepared.messages
            if m["role"] in ("user", "assistant") and m["content"] != req.message
        ]
        # 摘要上下文
        system_context = [
            m
            for m in prepared.messages
            if m["role"] == "system" and "摘要" in m.get("content", "")
        ]
        combined_history = system_context + history_for_agent

        async for event in _agent.stream_chat(
            req.message, combined_history or None
        ):
            if event.type == "text_delta":
                text = event.data.get("text", "")
                full_response += text
                payload = json.dumps(
                    {"chunk": text, "done": False}, ensure_ascii=False
                )
                yield f"data: {payload}\n\n"

            elif event.type == "tool_call":
                payload = json.dumps(
                    {
                        "chunk": "",
                        "done": False,
                        "toolCall": {
                            "name": event.data.get("name", ""),
                            "args": event.data.get("args", ""),
                            "status": "calling",
                        },
                    },
                    ensure_ascii=False,
                )
                yield f"data: {payload}\n\n"

            elif event.type == "tool_result":
                payload = json.dumps(
                    {
                        "chunk": "",
                        "done": False,
                        "toolCall": {
                            "name": event.data.get("name", ""),
                            "result": event.data.get("result", ""),
                            "status": "done",
                        },
                    },
                    ensure_ascii=False,
                )
                yield f"data: {payload}\n\n"

            elif event.type == "done":
                if full_response:
                    await _session_mgr.add_message(
                        req.session_id, "assistant", full_response
                    )

                msg_count = session.info.message_count + 2  # +user +assistant
                if _context_mgr.needs_summary(
                    msg_count, session.info.summary
                ):
                    asyncio.create_task(
                        _generate_summary(
                            req.session_id, session.info.summary
                        )
                    )

                # 首条消息自动生成标题
                if (
                    session.info.title == "New Chat"
                    and session.info.message_count <= 1
                ):
                    asyncio.create_task(
                        _auto_title(req.session_id, req.message)
                    )

                payload = json.dumps(
                    {"chunk": "", "done": True}, ensure_ascii=False
                )
                yield f"data: {payload}\n\n"

            elif event.type == "error":
                payload = json.dumps(
                    {
                        "chunk": "",
                        "done": True,
                        "error": event.data.get("error", "未知错误"),
                    },
                    ensure_ascii=False,
                )
                yield f"data: {payload}\n\n"

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


async def _generate_summary(
    session_id: str, existing_summary: str | None
) -> None:
    """后台任务：生成并存储对话摘要。"""
    if not _agent or not _session_mgr or not _context_mgr:
        return
    try:
        messages = await _session_mgr.get_history(session_id)
        prompt = _context_mgr.build_summary_prompt(messages, existing_summary)
        summary = await _agent.generate_summary(prompt)
        await _session_mgr.update_summary(session_id, summary)
    except Exception as e:
        print(f"[remnote-chat] 摘要生成失败: {e}", file=sys.stderr)


async def _auto_title(session_id: str, first_message: str) -> None:
    """后台任务：根据首条消息自动生成会话标题。"""
    if not _agent or not _session_mgr:
        return
    try:
        title = await _agent.generate_title(first_message)
        await _session_mgr.update_title(session_id, title)
    except Exception as e:
        print(f"[remnote-chat] 标题生成失败: {e}", file=sys.stderr)


# ── Session CRUD ──


@app.get("/sessions")
async def list_sessions(limit: int = 50):
    if not _session_mgr:
        raise HTTPException(503, "服务未就绪")
    sessions = await _session_mgr.list_sessions(limit)
    return {
        "sessions": [
            {
                "id": s.id,
                "title": s.title,
                "createdAt": s.created_at,
                "updatedAt": s.updated_at,
                "messageCount": s.message_count,
            }
            for s in sessions
        ]
    }


@app.post("/sessions")
async def create_session(req: CreateSessionRequest):
    if not _session_mgr:
        raise HTTPException(503, "服务未就绪")
    session = await _session_mgr.create_session(req.title)
    return {
        "id": session.info.id,
        "title": session.info.title,
        "createdAt": session.info.created_at,
    }


@app.get("/sessions/{session_id}")
async def get_session(session_id: str):
    if not _session_mgr:
        raise HTTPException(503, "服务未就绪")
    session = await _session_mgr.get_or_load(session_id)
    if session is None:
        raise HTTPException(404, "会话不存在")
    return {
        "id": session.info.id,
        "title": session.info.title,
        "createdAt": session.info.created_at,
        "updatedAt": session.info.updated_at,
        "messageCount": session.info.message_count,
    }


@app.patch("/sessions/{session_id}")
async def rename_session(session_id: str, req: RenameSessionRequest):
    if not _session_mgr:
        raise HTTPException(503, "服务未就绪")
    session = await _session_mgr.get_or_load(session_id)
    if session is None:
        raise HTTPException(404, "会话不存在")
    await _session_mgr.update_title(session_id, req.title)
    return {"ok": True}


@app.delete("/sessions/{session_id}")
async def delete_session(session_id: str):
    if not _session_mgr:
        raise HTTPException(503, "服务未就绪")
    ok = await _session_mgr.delete_session(session_id)
    if not ok:
        raise HTTPException(404, "会话不存在")
    return {"ok": True}


@app.get("/sessions/{session_id}/history")
async def get_session_history(session_id: str, limit: int | None = None):
    if not _session_mgr:
        raise HTTPException(503, "服务未就绪")
    messages = await _session_mgr.get_history(session_id, limit)
    return {
        "messages": [
            {
                "id": m.id,
                "role": m.role,
                "content": m.content,
                "timestamp": m.timestamp,
            }
            for m in messages
        ]
    }


# ── CLI entry point ──


def main():
    parser = argparse.ArgumentParser(description="RemNote Chat Server")
    parser.add_argument("--port", type=int, default=3005)
    parser.add_argument("--host", type=str, default="127.0.0.1")
    parser.add_argument(
        "--db-path", type=str, default=_default_db_path()
    )
    args = parser.parse_args()

    os.environ.setdefault("REMNOTE_CHAT_DB_PATH", args.db_path)

    uvicorn.run(app, host=args.host, port=args.port, log_level="info")


if __name__ == "__main__":
    main()
