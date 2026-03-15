# AGENTS.md - AI 代理开发指引（remnote-chat）

> 目标：让 Agent 在最短时间内拿到"做事所需信息 + 必须遵守的红线 + 常见踩坑经验 + 可下钻的结构地图"。
> 原则：**宏观信息 20–40 行**；**约束单点权威**；**经验只记踩坑**；**微观信息按代码目录就近存放**。

---

## 1. 宏观信息

- **项目是什么**：RemNote AI Chat，嵌入 RemNote 侧边栏的 AI 聊天助手。Python 守护进程提供 AI Agent（PydanticAI）+ 会话持久化，TypeScript Plugin 提供 React 聊天界面。通过 MCP 协议调用 remnote-bridge 的所有 RemNote 工具。
- **核心架构**：Entry 交付层（CLI + Plugin）通过协议连接 Backend 后端（daemon/→server/→core/）。Daemon 是长生命周期 asyncio 进程，Plugin 是 RemNote iframe 中的 React 组件。
- **与主项目的关系**：本项目是 `remnote-bridge-cli` 的 **git submodule**，通过 `remnote-bridge mcp` 子进程获取 RemNote 工具，不直接依赖主项目代码。
- **数据流向**：

```text
用户（RemNote 侧边栏）
    ↕ (Plugin Storage polling)
remnote-plugin/ (React UI)
    ↕ (WebSocket)
server/transport → server/handlers → core/ (PydanticAI Agent)
    ↕ (MCPServerStdio 子进程)
remnote-bridge mcp → RemNote SDK
    ↕
SQLite (会话 + 消息持久化)
```

- **技术栈总览**：

| 层 | 目录 | 语言/框架 | 关键依赖 |
|:--|:--|:--|:--|
| Entry: CLI | `src/remnote_chat/cli.py` | Python / argparse | subprocess, signal |
| Backend: 编排 | `src/remnote_chat/daemon/` | Python / asyncio | - |
| Backend: 传输 | `src/remnote_chat/server/` | Python / asyncio | websockets |
| Backend: 业务核心 | `src/remnote_chat/core/` | Python / asyncio | pydantic-ai, aiosqlite |
| Entry: Plugin UI | `remnote-plugin/src/` | TypeScript / React 17 | @remnote/plugin-sdk 0.0.46, Tailwind |

- **我应该从哪里开始看**：
  - 约束红线：见本文件第 2 节
  - 踩坑经验：见本文件第 3 节
  - 目录地图与接口契约：见本文件第 4 节

---

## 2. 约束（红线 / 强约束）

### 2.1 层边界（红线）

#### 2.1.1 整体架构

```
┌─ Entry 交付层（通过协议连接 daemon，不 import 后端代码）──┐
│  cli.py ──────子进程────→ daemon                          │
│  remnote-plugin/ ──WebSocket──→ daemon                    │
└───────────────────────────────────────────────────────────┘

┌─ Backend 后端（守护进程内部分层）─────────────────────────┐
│  daemon/   编排层（组装 + 生命周期）                       │
│     ↓                                                      │
│  server/   传输层（WS 收发 + 请求分发）                    │
│     ↓                                                      │
│  core/     业务核心层（会话、上下文、bridge、agent）        │
└──────↓─────────────────────────────────────────────────────┘
  根级文件    共享基础（models, config, pid, protocol）
```

#### 2.1.2 依赖方向（红线）

**Backend 内部**：
```
daemon/ (编排层)  →  server/ (传输层)  →  core/ (业务核心层)  →  根级共享基础
禁止反向。
```

**Entry 与 Backend 的边界**：
- **cli.py** 只依赖根级共享基础（config, pid），通过**子进程**启动 daemon，**禁止 import** core/、server/、daemon/
- **remnote-plugin/**（TypeScript）通过 **WebSocket** 与 daemon 通信，无 Python import 关系

#### 2.1.3 各文件职责边界

##### 根级文件（零依赖）

| 文件 | 干什么 | 不干什么 |
|:--|:--|:--|
| `models.py` | 定义 SessionInfo, Message, ActiveSession, StreamEvent, PreparedContext | 禁止 import 任何子包 |
| `protocol.py` | 定义 WS 协议消息 dataclass（文档作用） | 禁止 import 任何子包 |
| `config.py` | ChatConfig dataclass + 配置文件查找/加载 | 禁止 import 任何子包 |
| `pid.py` | PID 文件写入/读取/删除/存活检查 | 禁止 import 任何子包 |
| `cli.py` | **Entry**：CLI 命令入口（connect/disconnect/status） | 只依赖根级的 config 和 pid；**禁止 import core/、server/、daemon/** |

##### core/（业务核心层）

| 文件 | 干什么 | 不干什么 |
|:--|:--|:--|
| `core/storage.py` | SQLite 异步 CRUD（sessions + messages 表） | 禁止包含业务逻辑（缓存、截断） |
| `core/session.py` | 会话 CRUD + LRU 内存缓存 + 消息追加 | 禁止管理 WS 连接；禁止调用 bridge |
| `core/context.py` | **完整的上下文组装**：历史截断 + token 预算 + 焦点上下文注入 + 摘要注入 | 禁止管理 WS 连接 |
| `core/bridge.py` | `BridgeManager` 类：健康检查、自动连接、`ready` 状态、后台监控循环、焦点上下文获取 | 禁止管理 WS 连接；禁止处理用户消息 |
| `core/agent.py` | ChatAgent（MCP 生命周期管理、流式输出）、FilteredMCPServer、generate_title/summary | 禁止管理 WS 连接 |

##### server/（传输层）

| 文件 | 干什么 | 不干什么 |
|:--|:--|:--|
| `server/transport.py` | WS Server 启停、连接生命周期、心跳 ping/pong、消息 JSON 解析后按 type 分发给 handlers | 禁止包含业务逻辑（上下文组装、bridge 检查、摘要触发） |
| `server/handlers.py` | `ChatHandler`：聊天编排（加载会话→准备上下文→检查 bridge→流式转发→存回复→触发摘要/标题）；`SessionHandler`：会话 CRUD 路由。通过构造注入的回调发送消息 | 禁止管理 WS 连接和心跳 |

##### daemon/（编排层）

| 文件 | 干什么 | 不干什么 |
|:--|:--|:--|
| `daemon/main.py` | 组件初始化（storage→session→agent→context→bridge）→ 创建 WsServer → 启动 plugin HTTP → 信号处理 → 超时 → 优雅关闭 | — |
| `daemon/plugin_server.py` | Plugin 静态文件 HTTP 服务（后台线程，带 CORS） | 禁止依赖 core/ 或 server/ 的业务模块 |

---

## 3. 经验

---

## 4. 微观信息

> 本层级的结构地图和关键路径，遵守唯一事实源原则。

### 4.1 目录结构

```
remnote-chat/                          (git submodule)
├── pyproject.toml                     (Python 包配置，入口: remnote-chat)
├── uv.lock                            (Python 依赖锁定)
├── src/remnote_chat/                  ← Python 后端（守护进程 + CLI）
│   ├── __init__.py                    # 包初始化 (版本号)
│   ├── __main__.py                    # 入口分流：CLI 或 --daemon
│   ├── cli.py                         # Entry: CLI 入口（connect/disconnect/status）
│   ├── models.py                      # 共享基础：数据模型（不变）
│   ├── protocol.py                    # 共享基础：WS 协议类型定义（不变）
│   ├── config.py                      # 共享基础：配置加载（不变）
│   ├── pid.py                         # 共享基础：PID 文件管理（不变）
│   │
│   ├── core/                          ← Backend: 业务核心层
│   │   ├── __init__.py
│   │   ├── storage.py                 # SQLite 异步 CRUD
│   │   ├── session.py                 # 会话管理 + LRU 缓存
│   │   ├── context.py                 # 上下文完整组装（截断+焦点+摘要）
│   │   ├── bridge.py                  # BridgeManager 类（状态+监控+焦点获取）
│   │   └── agent.py                   # ChatAgent + FilteredMCPServer
│   │
│   ├── server/                        ← Backend: 传输层
│   │   ├── __init__.py
│   │   ├── transport.py               # WS 连接管理、心跳、消息分发
│   │   └── handlers.py                # ChatHandler + SessionHandler（业务编排）
│   │
│   └── daemon/                        ← Backend: 守护进程编排层
│       ├── __init__.py
│       ├── main.py                    # 守护进程主循环（组装 core + server）
│       └── plugin_server.py           # Plugin 静态文件 HTTP 服务器
│
├── remnote-plugin/                    ← TypeScript 前端（独立 npm 项目）
│   ├── package.json                   # npm 包配置
│   ├── tsconfig.json                  # TypeScript 配置
│   ├── webpack.config.js              # Webpack 多入口编译
│   ├── tailwind.config.js             # Tailwind CSS 配置
│   ├── src/
│   │   ├── types.ts                   # 共享类型定义
│   │   ├── ws-client.ts               # WS 客户端（自动重连、指数退避）
│   │   ├── stream-accumulator.ts      # 流式内容累积器（segments 模型）
│   │   ├── settings.ts                # 常量（WS URL、版本号）
│   │   ├── style.css                  # 全局样式
│   │   ├── index.css                  # Tailwind 编译输出
│   │   ├── hooks/
│   │   │   ├── useStoragePolling.ts   # storage 轮询 + 事件分发
│   │   │   └── useChatActions.ts      # 用户操作（send/newSession/delete/rename）
│   │   └── widgets/
│   │       ├── index.tsx              # 插件入口：WS 连接 + StreamAccumulator
│   │       └── chat_widget.tsx        # React 聊天界面（使用 hooks）
│   └── dist/                          # Webpack 构建输出
├── tests/                             ← Python 测试
│   ├── test_session.py                # SessionManager 测试
│   ├── test_storage.py                # ChatStorage 测试
│   ├── test_context.py                # ContextManager 测试（含 build_full_context）
│   └── test_pid.py                    # PID 管理测试
├── scripts/                           # 构建脚本
└── .claude/                           # Claude Code 配置
```

### 4.2 WS 协议消息格式

#### Plugin → Daemon

```jsonc
// 握手
{ "type": "hello", "version": "0.1.1", "capabilities": [] }

// 聊天请求
{ "type": "chat", "id": "<请求ID>", "sessionId": "<会话ID>", "message": "<用户消息>" }

// 会话操作
{ "type": "session_request", "id": "<请求ID>", "operation": "list|create|get|delete|rename|history", "payload": {} }

// 心跳响应
{ "type": "pong" }
```

#### Daemon → Plugin

```jsonc
// 聊天流事件
{ "type": "chat_stream", "id": "<请求ID>", "event": "text_delta|tool_call|tool_result|done|error", "data": {} }

// 会话响应
{ "type": "session_response", "id": "<请求ID>", "result": any, "error": "..." }

// Bridge 状态推送
{ "type": "bridge_status", "status": "checking|connected|failed", "message": "..." }

// 心跳
{ "type": "ping" }

// 自动标题更新（特殊 session_response）
{ "type": "session_response", "id": "__auto_title__", "result": { "sessionId": "...", "title": "...", "event": "title_updated" } }
```

### 4.3 配置管理

**配置查找顺序**（优先级从高到低）：
1. 环境变量 `$REMNOTE_CHAT_CONFIG` 指定路径
2. 从当前目录向上查找 `.remnote-chat.json`（到 `.git` 停止）
3. `~/.remnote-chat/config.json`

**完整配置字段**：

| 字段 | 类型 | 默认值 | 说明 |
|:--|:--|:--|:--|
| `ws_port` | int | 3010 | WS Server 端口 |
| `plugin_port` | int | 23000 | Plugin HTTP 服务器端口 |
| `daemon_timeout_minutes` | int | 30 | 无活动自动关闭（分钟） |
| `endpoint` | str | `https://api.openai.com/v1` | LLM API 端点 |
| `model` | str | `gpt-4o` | 模型名称 |
| `api_key` | str | `""` | API Key（必填） |
| `system_prompt` | str | `""` | 自定义系统提示（空则用默认） |
| `max_history_tokens` | int | 8000 | 上下文窗口 token 上限 |
| `summary_threshold` | int | 20 | 触发自动摘要的消息条数 |
| `mcp_command` | str | `remnote-bridge` | MCP 命令 |
| `mcp_args` | str | `mcp` | MCP 参数（空格分隔） |
| `db_path` | str | `~/.remnote-chat/chat.db` | SQLite 数据库路径 |

**环境变量**（内部使用，CLI → 子进程传递）：
- `_REMNOTE_CHAT_CONFIG_JSON`：序列化后的配置 JSON
- `_REMNOTE_CHAT_READY_FD`：管道 FD，子进程写 `"ready\n"` 通知父进程

### 4.4 数据库 Schema

```sql
CREATE TABLE sessions (
    id          TEXT PRIMARY KEY,       -- uuid4().hex[:12]
    title       TEXT NOT NULL DEFAULT 'New Chat',
    created_at  REAL NOT NULL,          -- Unix timestamp
    updated_at  REAL NOT NULL,
    summary     TEXT                    -- LLM 生成的摘要
);

CREATE TABLE messages (
    id          TEXT PRIMARY KEY,       -- uuid4().hex[:16]
    session_id  TEXT NOT NULL,
    role        TEXT NOT NULL CHECK(role IN ('user', 'assistant', 'system')),
    content     TEXT NOT NULL,
    timestamp   REAL NOT NULL,
    FOREIGN KEY (session_id) REFERENCES sessions(id) ON DELETE CASCADE
);

CREATE INDEX idx_messages_session ON messages(session_id, timestamp);
```

- WAL 模式（提高并发读性能）
- 外键约束启用（CASCADE 删除）

### 4.5 Daemon 生命周期

```
remnote-chat connect
    │
    ├─ fork 子进程（python -m remnote_chat --daemon）
    ├─ 通过 pipe 传递 _REMNOTE_CHAT_READY_FD
    └─ 等待 "ready" 信号（30s 超时）
         │
         ↓ （子进程内部）
    daemon/main.py::run_daemon()
    ├─ 初始化：storage → session_mgr → agent → context_mgr → bridge_mgr
    ├─ 启动 WS Server（ws://127.0.0.1:3010）
    ├─ 启动 Plugin HTTP Server（http://127.0.0.1:23000）
    ├─ 写 PID 文件（~/.remnote-chat/daemon.pid）
    ├─ 写 "ready\n" → pipe
    ├─ 注册 SIGTERM/SIGINT 信号处理
    ├─ 启动超时定时器
    └─ await shutdown_event.wait()
         │
         ↓ （Plugin 连接时）
    transport._handle_connection()
    ├─ agent.restart()  ← 在当前 task 中重建 MCP session
    ├─ bridge_mgr.monitor_loop()（后台 task）
    ├─ heartbeat（每 30s ping）
    └─ 消息循环 → chat_handler / session_handler
```

### 4.6 Handlers 解耦方式

handlers 通过构造注入的回调与 WS 层通信，不直接接触 WebSocket：

```python
class ChatHandler:
    def __init__(
        self,
        agent: ChatAgent,
        session_mgr: SessionManager,
        context_mgr: ContextManager,
        bridge_mgr: BridgeManager,
        send_event: Callable[[str, str, dict], Awaitable[None]],   # (req_id, event_type, data)
        send_message: Callable[[dict], Awaitable[None]],           # raw JSON message
    ): ...

class SessionHandler:
    def __init__(
        self,
        session_mgr: SessionManager,
        send_response: Callable[[str, Any, str | None], Awaitable[None]],  # (req_id, result, error)
    ): ...
```

### 4.7 Agent 信息获取指南

> 与主项目一致：**禁止**跳过搜索直接猜测代码结构。

| 工具 | 适用场景 |
|:-----|:-----|
| **`Glob` / `Grep`** | 已知模式的精确搜索 |
| **`Explore Agent`** | 多轮搜索、理解完整调用链 |

### 4.8 命名约定

本项目按运行时边界和依赖方向划分"层"：

| 称呼 | 对应目录 | 运行时 |
|:--|:--|:--|
| Entry: CLI | `cli.py` | 短生命周期 Python 进程 |
| Entry: Plugin | `remnote-plugin/src/` | RemNote iframe（浏览器） |
| Backend: 编排层 | `daemon/` | 长生命周期 asyncio 进程 |
| Backend: 传输层 | `server/` | 长生命周期 asyncio 进程 |
| Backend: 业务核心层 | `core/` | 长生命周期 asyncio 进程 |

### 4.9 测试运行

```bash
# 安装开发依赖
uv pip install -e ".[dev]"

# 运行全部测试
uv run pytest tests/

# 运行单个测试
uv run pytest -v tests/test_session.py

# Plugin webpack 构建
cd remnote-plugin && npx cross-env NODE_ENV=production webpack
```
