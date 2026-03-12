"""PydanticAI Agent — MCP 工具集成 + 流式输出。

通过 MCPServerStdio 连接 remnote-bridge MCP server，
获取所有 RemNote 工具（read, edit, search 等）。
使用 agent.iter() 流式输出，暴露 tool call 过程。
"""

from __future__ import annotations

import json
import os
from collections.abc import AsyncIterator

from pydantic_ai import Agent
from pydantic_ai.agent import CallToolsNode, ModelRequestNode
from pydantic_ai.mcp import MCPServerStdio
from pydantic_ai.messages import (
    FunctionToolCallEvent,
    FunctionToolResultEvent,
    ModelRequest,
    ModelResponse,
    PartDeltaEvent,
    SystemPromptPart,
    TextPart,
    TextPartDelta,
    UserPromptPart,
)
from pydantic_ai.models.openai import OpenAIModel

from .models import StreamEvent

DEFAULT_SYSTEM_PROMPT = """\
你是一个集成在 RemNote 中的 AI 助手。你可以使用工具来读取、编辑、搜索和浏览用户的 RemNote 知识库。

核心能力：
- search: 按关键词搜索 Rem
- read-rem: 读取单个 Rem 的内容
- read-tree: 读取 Rem 及其子节点的树结构
- edit-rem: 编辑 Rem 的文本内容（str_replace 风格）
- edit-tree: 编辑 Rem 树中的任意节点
- read-globe: 读取知识库顶层结构
- read-context: 读取用户在 RemNote 中的当前焦点上下文

使用原则：
- 用户询问笔记内容时，先用 search 或 read 工具查找
- 编辑前总是先读取当前内容
- 回答简洁有帮助
- 展示 Rem 内容时注意可读性
- 工具调用失败时解释错误并建议替代方案
"""


class ChatAgent:
    """封装 PydanticAI Agent，管理 MCP server 生命周期。"""

    def __init__(
        self,
        endpoint: str,
        model_name: str,
        api_key: str,
        mcp_command: str = "remnote-bridge",
        mcp_args: list[str] | None = None,
        system_prompt: str | None = None,
    ) -> None:
        self._endpoint = endpoint
        self._model_name = model_name
        self._api_key = api_key
        self._system_prompt = system_prompt or DEFAULT_SYSTEM_PROMPT
        self._mcp_command = mcp_command
        self._mcp_args = mcp_args or ["mcp"]

        self._model = OpenAIModel(
            self._model_name,
            base_url=self._endpoint,
            api_key=self._api_key,
        )

        self._mcp_server = MCPServerStdio(
            self._mcp_command,
            args=self._mcp_args,
            timeout=30,
        )

        self._agent = Agent(
            self._model,
            system_prompt=self._system_prompt,
            toolsets=[self._mcp_server],
        )

        self._started = False

    async def start(self) -> None:
        if not self._started:
            await self._agent.__aenter__()
            self._started = True

    async def stop(self) -> None:
        if self._started:
            await self._agent.__aexit__(None, None, None)
            self._started = False

    async def stream_chat(
        self,
        user_message: str,
        message_history: list[dict[str, str]] | None = None,
    ) -> AsyncIterator[StreamEvent]:
        """流式聊天，yield text_delta / tool_call / tool_result / done / error 事件。"""
        if not self._started:
            await self.start()

        try:
            history = _convert_history(message_history) if message_history else None

            async with self._agent.iter(
                user_message, message_history=history
            ) as run:
                async for node in run:
                    if isinstance(node, ModelRequestNode):
                        async with node.stream(run.ctx) as stream:
                            async for event in stream:
                                if isinstance(event, PartDeltaEvent) and isinstance(
                                    event.delta, TextPartDelta
                                ):
                                    yield StreamEvent(
                                        type="text_delta",
                                        data={"text": event.delta.content_delta},
                                    )
                    elif isinstance(node, CallToolsNode):
                        async with node.stream(run.ctx) as stream:
                            async for event in stream:
                                if isinstance(event, FunctionToolCallEvent):
                                    try:
                                        args_str = json.dumps(
                                            event.part.args, ensure_ascii=False
                                        )
                                    except (TypeError, ValueError):
                                        args_str = str(event.part.args)
                                    yield StreamEvent(
                                        type="tool_call",
                                        data={
                                            "name": event.part.tool_name,
                                            "args": args_str,
                                            "status": "calling",
                                        },
                                    )
                                elif isinstance(event, FunctionToolResultEvent):
                                    try:
                                        result_str = str(event.result.content)[:500]
                                    except Exception:
                                        result_str = "(result)"
                                    yield StreamEvent(
                                        type="tool_result",
                                        data={
                                            "name": event.tool_name,
                                            "result": result_str,
                                            "status": "done",
                                        },
                                    )

            yield StreamEvent(type="done")

        except Exception as e:
            yield StreamEvent(type="error", data={"error": str(e)})

    async def generate_text(self, prompt: str, system: str | None = None) -> str:
        """不带工具的纯文本生成（用于摘要、标题等辅助任务）。"""
        helper = Agent(
            self._model,
            system_prompt=system or "You are a helpful assistant.",
        )
        result = await helper.run(prompt)
        return str(result.output)

    async def generate_title(self, first_message: str) -> str:
        """根据第一条消息生成简短会话标题。"""
        title = await self.generate_text(
            first_message,
            system=(
                "根据以下消息生成一个简短标题（最多 6 个词）。"
                "只返回标题本身，不要任何其他内容。"
            ),
        )
        return title.strip().strip('"').strip("'")[:50]

    async def generate_summary(self, prompt: str) -> str:
        """生成对话摘要。"""
        return await self.generate_text(
            prompt, system="你是一个对话摘要助手，请生成简洁的中文摘要。"
        )


def _convert_history(
    messages: list[dict[str, str]],
) -> list[ModelRequest | ModelResponse]:
    """将 {"role": ..., "content": ...} 格式转换为 PydanticAI 消息格式。"""
    result: list[ModelRequest | ModelResponse] = []
    for msg in messages:
        role = msg["role"]
        content = msg["content"]
        if role == "user":
            result.append(ModelRequest(parts=[UserPromptPart(content=content)]))
        elif role == "assistant":
            result.append(ModelResponse(parts=[TextPart(content=content)]))
        elif role == "system":
            result.append(
                ModelRequest(parts=[SystemPromptPart(content=content)])
            )
    return result


def create_agent_from_env() -> ChatAgent:
    """从环境变量创建 ChatAgent（供 server.py 使用）。"""
    return ChatAgent(
        endpoint=os.environ.get("REMNOTE_CHAT_ENDPOINT", "https://api.openai.com/v1"),
        model_name=os.environ.get("REMNOTE_CHAT_MODEL", "gpt-4o"),
        api_key=os.environ.get("REMNOTE_CHAT_API_KEY", ""),
        mcp_command=os.environ.get("REMNOTE_CHAT_MCP_COMMAND", "remnote-bridge"),
        mcp_args=os.environ.get("REMNOTE_CHAT_MCP_ARGS", "mcp").split(),
        system_prompt=os.environ.get("REMNOTE_CHAT_SYSTEM_PROMPT") or None,
    )
