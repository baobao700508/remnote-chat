/**
 * Chat Widget — 聊天 UI（右侧边栏）
 *
 * 通过 plugin.storage polling 与 index.tsx 通信：
 * - 读取 chat-status、chat-stream、session-response
 * - 写入 chat-command（发送聊天/会话操作请求）
 */

import { renderWidget, usePlugin } from '@remnote/plugin-sdk';
import React, { useEffect, useRef } from 'react';
import ReactMarkdown from 'react-markdown';
import remarkGfm from 'remark-gfm';
import '../style.css';
import '../index.css';
import type { ChatMessage, MessageSegment } from '../types';
import { useStoragePolling } from '../hooks/useStoragePolling';
import { useChatActions } from '../hooks/useChatActions';

// ── Markdown 代码块组件 ──

function CodeBlock({ inline, className, children, ...props }: any) {
  if (inline) {
    return <code {...props}>{children}</code>;
  }
  const lang = className?.replace('language-', '') || '';
  return (
    <pre>
      {lang && <div className="chat-code-lang">{lang}</div>}
      <code className={className} {...props}>
        {children}
      </code>
    </pre>
  );
}

// ── 打字指示器 ──

function TypingIndicator() {
  return (
    <div className="chat-typing">
      <div className="chat-typing-dot" />
      <div className="chat-typing-dot" />
      <div className="chat-typing-dot" />
    </div>
  );
}

// ── 图标组件 ──

function SendIcon() {
  return (
    <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.5" strokeLinecap="round" strokeLinejoin="round">
      <line x1="22" y1="2" x2="11" y2="13" />
      <polygon points="22 2 15 22 11 13 2 9 22 2" />
    </svg>
  );
}

function EditIcon({ size = 12 }: { size?: number }) {
  return (
    <svg width={size} height={size} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
      <path d="M11 4H4a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h14a2 2 0 0 0 2-2v-7" />
      <path d="M18.5 2.5a2.121 2.121 0 0 1 3 3L12 15l-4 1 1-4 9.5-9.5z" />
    </svg>
  );
}

// ── 主组件 ──

function ChatWidget() {
  const plugin = usePlugin();
  const messagesEndRef = useRef<HTMLDivElement>(null);

  // 状态管理
  const polling = useStoragePolling(plugin);
  const actions = useChatActions({
    isStreaming: polling.isStreaming,
    currentSessionId: polling.currentSessionId,
    sessions: polling.sessions,
    activeStreamIdRef: polling.activeStreamIdRef,
    setMessages: polling.setMessages,
    setIsStreaming: polling.setIsStreaming,
    setSessions: polling.setSessions,
    setCurrentSessionId: polling.setCurrentSessionId,
    sendCommand: polling.sendCommand,
    sendSessionOp: polling.sendSessionOp,
    selectSession: polling.selectSession,
  });

  // 自动滚动
  useEffect(() => {
    messagesEndRef.current?.scrollIntoView({ behavior: 'smooth' });
  }, [polling.messages]);

  // ── Segments 渲染 ──

  function renderAssistantContent(msg: ChatMessage) {
    const segments =
      msg.segments && msg.segments.length > 0
        ? msg.segments
        : msg.content
          ? [{ type: 'text' as const, content: msg.content }]
          : [];

    const isActiveStream = polling.isStreaming && msg.id === polling.activeStreamIdRef.current;

    // 无内容 → 打字指示器
    if (segments.length === 0 && isActiveStream) {
      return (
        <div className="chat-bubble chat-bubble--assistant">
          <TypingIndicator />
        </div>
      );
    }

    // 判断是否需要在末尾追加"思考中"指示器
    // （最后一个 segment 是已完成的 tool_calls，模型正在思考下一步）
    const lastSeg = segments[segments.length - 1];
    const showThinking = isActiveStream && lastSeg?.type === 'tool_calls'
      && lastSeg.calls?.every((c) => c.status === 'done');

    const rendered = segments.map((seg, i) => {
      if (seg.type === 'text' && seg.content) {
        return (
          <div key={i} className="chat-bubble chat-bubble--assistant">
            <div className="chat-markdown">
              <ReactMarkdown
                remarkPlugins={[remarkGfm]}
                components={{ code: CodeBlock }}
              >
                {seg.content}
              </ReactMarkdown>
            </div>
          </div>
        );
      }
      if (seg.type === 'tool_calls' && seg.calls && seg.calls.length > 0) {
        return (
          <div key={i} className="chat-tools">
            {seg.calls.map((tc, j) => (
              <div
                key={j}
                className={`chat-tool${tc.status === 'done' ? ' chat-tool--done' : ''}`}
              >
                <span className="chat-tool-icon">
                  {tc.status === 'calling' ? '\u23F3' : '\u2713'}
                </span>
                <span className="chat-tool-name">{tc.name}</span>
                {tc.result && (
                  <div className="chat-tool-result">
                    {tc.result.substring(0, 200)}
                  </div>
                )}
              </div>
            ))}
          </div>
        );
      }
      return null;
    });

    if (showThinking) {
      rendered.push(
        <div key="thinking" className="chat-bubble chat-bubble--assistant">
          <TypingIndicator />
        </div>
      );
    }

    return rendered;
  }

  // ── 渲染 ──

  const { status, bridgeStatus, bridgeMessage, messages, sessions, isStreaming, currentSessionId } = polling;
  const { input, setInput, showSessionList, setShowSessionList, editingSessionId, editingTitle, setEditingTitle, handleSend, handleNewSession, handleDeleteSession, startRename, commitRename, cancelRename } = actions;

  const currentSession = sessions.find((s) => s.id === currentSessionId);
  const statusClass =
    status === 'connected' ? 'connected' : status === 'connecting' ? 'connecting' : 'disconnected';

  const bridgeReady = bridgeStatus === 'connected';
  const canSend = !!input.trim() && !isStreaming && status === 'connected' && !!currentSessionId && bridgeReady;
  const showBridgeOverlay = status === 'connected' && bridgeStatus !== 'connected';

  return (
    <div className="chat-container">
      {/* Bridge 连接遮罩层 */}
      {showBridgeOverlay && (
        <div className="bridge-overlay">
          <div className="bridge-overlay-content">
            <div className="bridge-overlay-spinner" />
            <div className="bridge-overlay-title">正在连接 RemNote</div>
            <div className="bridge-overlay-desc">{bridgeMessage || '正在检查 remnote-bridge 状态...'}</div>
          </div>
        </div>
      )}

      {/* 顶部栏 */}
      <div className="chat-header">
        <div className="chat-header-left">
          <div className={`chat-status-dot chat-status-dot--${statusClass}`} />
          {editingSessionId === currentSessionId && currentSessionId ? (
            <input
              className="chat-rename-input"
              autoFocus
              value={editingTitle}
              onChange={(e) => setEditingTitle(e.target.value)}
              onBlur={() => commitRename(currentSessionId)}
              onKeyDown={(e) => {
                if (e.key === 'Enter') commitRename(currentSessionId);
                else if (e.key === 'Escape') cancelRename();
              }}
            />
          ) : (
            <>
              <button
                className="chat-session-btn"
                onClick={() => setShowSessionList(!showSessionList)}
              >
                {currentSession?.title || 'RemNote Chat'}
                <span className={`chevron${showSessionList ? ' chevron--open' : ''}`}>{'\u25BE'}</span>
              </button>
              {currentSession && (
                <button
                  className="chat-header-edit-btn"
                  onClick={() => startRename(currentSession.id, currentSession.title)}
                  title="重命名会话"
                >
                  <EditIcon size={12} />
                </button>
              )}
            </>
          )}
        </div>
        <button
          className="chat-new-btn"
          onClick={handleNewSession}
          title="新建会话"
        >
          +
        </button>
      </div>

      {/* 会话列表 */}
      {showSessionList && (
        <div className="chat-session-list">
          {sessions.map((s) => (
            <div
              key={s.id}
              className={`chat-session-item${s.id === currentSessionId ? ' chat-session-item--active' : ''}`}
              onClick={() => {
                polling.selectSession(s.id);
                setShowSessionList(false);
              }}
            >
              {editingSessionId === s.id ? (
                <input
                  className="chat-rename-input"
                  autoFocus
                  value={editingTitle}
                  onClick={(e) => e.stopPropagation()}
                  onChange={(e) => setEditingTitle(e.target.value)}
                  onBlur={() => commitRename(s.id)}
                  onKeyDown={(e) => {
                    if (e.key === 'Enter') commitRename(s.id);
                    else if (e.key === 'Escape') cancelRename();
                  }}
                />
              ) : (
                <span className="chat-session-item-title">{s.title}</span>
              )}
              <div className="chat-session-actions">
                <button
                  className="chat-session-action-btn"
                  onClick={(e) => {
                    e.stopPropagation();
                    startRename(s.id, s.title);
                  }}
                  title="重命名"
                >
                  <EditIcon size={11} />
                </button>
                <button
                  className="chat-session-action-btn chat-session-action-btn--delete"
                  onClick={(e) => {
                    e.stopPropagation();
                    handleDeleteSession(s.id);
                  }}
                  title="删除会话"
                >
                  {'\u2715'}
                </button>
              </div>
            </div>
          ))}
          {sessions.length === 0 && (
            <div className="chat-session-empty">暂无会话</div>
          )}
        </div>
      )}

      {/* 消息列表 */}
      <div className="chat-messages">
        {status !== 'connected' && (
          <div className="chat-empty-state">
            <div className="bridge-overlay-spinner" />
            正在连接守护进程...
          </div>
        )}

        {status === 'connected' && messages.length === 0 && !isStreaming && (
          <div className="chat-empty-state">
            <div className="chat-empty-state-icon">{'\uD83D\uDCAC'}</div>
            输入消息开始聊天
          </div>
        )}

        {messages.map((msg) => (
          <div
            key={msg.id}
            className={`chat-message chat-message--${msg.role}`}
          >
            <span className="chat-message-label">
              {msg.role === 'user' ? '你' : 'AI'}
            </span>

            {msg.role === 'user' ? (
              <div className="chat-bubble chat-bubble--user">{msg.content}</div>
            ) : (
              <div className="chat-assistant-flow">
                {renderAssistantContent(msg)}
              </div>
            )}
          </div>
        ))}
        <div ref={messagesEndRef} />
      </div>

      {/* 输入区域 */}
      <div className="chat-input-area">
        <input
          className="chat-input"
          type="text"
          value={input}
          onChange={(e) => setInput(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === 'Enter' && !e.shiftKey) {
              e.preventDefault();
              handleSend();
            }
          }}
          placeholder={
            status !== 'connected'
              ? '等待连接...'
              : !currentSessionId
                ? '请先创建会话'
                : '输入消息...'
          }
          disabled={status !== 'connected' || isStreaming}
        />
        <button
          className="chat-send-btn"
          onClick={handleSend}
          disabled={!canSend}
          title="发送"
        >
          <SendIcon />
        </button>
      </div>
    </div>
  );
}

renderWidget(ChatWidget);
