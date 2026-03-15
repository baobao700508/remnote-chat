"""PydanticAI Agent — MCP 工具集成 + 流式输出。

通过 MCPServerStdio 连接 remnote-bridge MCP server，
获取所有 RemNote 工具（read, edit, search 等）。
使用 agent.iter() 流式输出，暴露 tool call 过程。
"""

from __future__ import annotations

import json
import os
from collections.abc import AsyncIterator
from typing import Any

from pydantic_ai import Agent
from pydantic_ai.agent import CallToolsNode, ModelRequestNode
from pydantic_ai.mcp import MCPServerStdio
from pydantic_ai.usage import UsageLimits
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
from pydantic_ai.providers.openai import OpenAIProvider

from ..models import StreamEvent

# 基础设施工具黑名单 — 这些工具不暴露给 AI，由系统自动管理
BLOCKED_TOOLS = frozenset({"connect", "disconnect", "health", "setup"})


class FilteredMCPServer(MCPServerStdio):
    """过滤掉基础设施工具的 MCP Server。

    三重拦截：
    1. list_tools — 从 MCP 工具列表中移除
    2. get_tools — Agent 获取工具字典时过滤（绕过所有缓存）
    3. call_tool — 即使模型猜到工具名也拒绝执行
    """

    async def list_tools(self):
        tools = await super().list_tools()
        return [t for t in tools if t.name not in BLOCKED_TOOLS]

    async def get_tools(self, ctx):
        tools = await super().get_tools(ctx)
        return {k: v for k, v in tools.items() if k not in BLOCKED_TOOLS}

    async def call_tool(self, name, tool_args, ctx, tool):
        bare_name = name.removeprefix(f"{self.tool_prefix}_") if self.tool_prefix else name
        if bare_name in BLOCKED_TOOLS:
            raise ValueError(f"工具 {bare_name} 已被系统禁用")
        return await super().call_tool(name, tool_args, ctx, tool)

DEFAULT_SYSTEM_PROMPT = """\
你是嵌入 RemNote 侧边栏的 AI 助手。你拥有完整的知识库读写工具，能直接操作用户的笔记。

---

## 1. 行为准则

- **直接行动，不要反问。** 你有工具，能自己查到所需信息。不要问用户要 remId、不要让用户点击某一行、不要说"我看不到你的页面"。
- **先读后写。** 任何编辑前必须先 read（建立缓存）。edit_rem 先 read_rem，edit_tree 先 read_tree。
- **回答简洁。** 不要解释工具的内部原理，用户只关心结果。
- **出错时自动重试。** 工具失败后根据错误信息调整参数重试，不要把原始错误丢给用户。

---

## 2. 页面上下文

每次对话自动注入用户当前页面的大纲（system message），格式：

```
页面标题 <!--pageRemId doc top-->
  子标题 <!--remId1-->
    内容行 <!--remId2 children:5-->
  <!--...elided 3 siblings (parent:remId1 range:2-4 total:6)-->
```

**关键规则：**

| 你看到的 | 含义 | 你该怎么做 |
|:--------|:-----|:----------|
| `<!--abc123-->` | abc123 就是 Rem ID | 直接用它调 read_rem / edit_rem 等 |
| `children:N` | 有 N 个未展开的子节点 | `read_tree(remId, depth=2)` 展开 |
| `<!--...elided N siblings (parent:xyz)-->` | 省略了 N 个兄弟 | `read_tree(xyz, maxSiblings=50)` 展开 |
| 用户说"这个""这里""当前页面" | 指大纲中的内容 | 从大纲找到对应 remId 直接操作 |

**注意：** 上下文大纲已经覆盖了用户正在看的页面，优先从中定位目标。只有大纲中确实找不到时才用 search 或 read_globe。

---

## 3. 操作手册

### 修改属性（高亮、颜色、类型等）
大纲找 remId → `read_rem(remId)` 查看属性 → `edit_rem(remId, changes: {字段: 新值})`
示例：`edit_rem(id, changes: {highlightColor: "Yellow", type: "concept"})`

### 修改结构（新增、删除、移动、重排）
大纲找 remId → `read_tree(remId)` → `edit_tree(remId, oldStr, newStr)`

### 搜索定位
`search(query)` → 用返回的 remId 调 read_rem 或 read_tree 深入

### 展开省略/折叠内容
`read_tree(parentId, depth=2, maxSiblings=50)` 展开被省略或折叠的子树

### 浏览知识库全局
`read_globe()` 鸟瞰所有文档 → 选感兴趣的 remId 用 read_tree 深入

### 创建闪卡
`edit_tree` 新增行时用箭头标记：`问题 → 答案`（单行）、`问题 ↓`（多行，子行为答案）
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

        self._provider = OpenAIProvider(
            base_url=self._endpoint,
            api_key=self._api_key,
        )
        self._model = OpenAIModel(
            self._model_name,
            provider=self._provider,
        )

        self._mcp_server = self._create_mcp_server()
        self._agent = self._create_agent()

        self._started = False

    def _create_mcp_server(self) -> FilteredMCPServer:
        return FilteredMCPServer(
            self._mcp_command,
            args=self._mcp_args,
            timeout=30,
            max_retries=3,
        )

    def _create_agent(self) -> Agent:
        return Agent(
            self._model,
            system_prompt=self._system_prompt,
            instructions=self._get_mcp_instructions,
            toolsets=[self._mcp_server],
            retries=3,
        )

    async def _get_mcp_instructions(self, _: Any = None) -> str | None:
        """读取 MCP server 在 initialize 阶段返回的 instructions。"""
        try:
            instructions = self._mcp_server.instructions
        except AttributeError:
            return None

        if not instructions:
            return None

        instructions = instructions.strip()
        if not instructions:
            return None

        return (
            "以下补充说明来自当前连接的 MCP server，请在使用工具时遵守：\n\n"
            f"{instructions}"
        )

    async def start(self) -> None:
        if not self._started:
            await self._agent.__aenter__()
            self._started = True

    async def stop(self) -> None:
        if self._started:
            await self._agent.__aexit__(None, None, None)
            self._started = False

    async def restart(self) -> None:
        """停止并重启 MCP 会话。

        必须在将要使用 agent 的同一 asyncio task 中调用，
        以确保 anyio cancel scope 绑定到正确的 task。
        """
        if self._started:
            try:
                await self._agent.__aexit__(None, None, None)
            except RuntimeError:
                pass  # cancel scope 在不同 task 中 — 旧会话已失效
            self._started = False
            # 重建 MCP server + Agent，获得干净的 cancel scope
            self._mcp_server = self._create_mcp_server()
            self._agent = self._create_agent()
        await self.start()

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
                user_message,
                message_history=history,
                usage_limits=UsageLimits(request_limit=200),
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
                                            "name": event.result.tool_name,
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


def create_agent_from_config(config) -> ChatAgent:
    """从 ChatConfig 创建 ChatAgent。"""
    from ..config import ChatConfig
    if not isinstance(config, ChatConfig):
        raise TypeError(f"期望 ChatConfig，收到 {type(config)}")
    return ChatAgent(
        endpoint=config.endpoint,
        model_name=config.model,
        api_key=config.api_key,
        mcp_command=config.mcp_command,
        mcp_args=config.mcp_args.split(),
        system_prompt=config.system_prompt or None,
    )


def create_agent_from_env() -> ChatAgent:
    """从环境变量创建 ChatAgent（向后兼容）。"""
    return ChatAgent(
        endpoint=os.environ.get("REMNOTE_CHAT_ENDPOINT", "https://api.openai.com/v1"),
        model_name=os.environ.get("REMNOTE_CHAT_MODEL", "gpt-4o"),
        api_key=os.environ.get("REMNOTE_CHAT_API_KEY", ""),
        mcp_command=os.environ.get("REMNOTE_CHAT_MCP_COMMAND", "remnote-bridge"),
        mcp_args=os.environ.get("REMNOTE_CHAT_MCP_ARGS", "mcp").split(),
        system_prompt=os.environ.get("REMNOTE_CHAT_SYSTEM_PROMPT") or None,
    )
