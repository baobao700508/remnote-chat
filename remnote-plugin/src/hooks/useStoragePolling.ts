/**
 * useStoragePolling — storage 轮询 + 事件分发
 *
 * 封装 plugin.storage 轮询逻辑，监听：
 * - chat-status: WS 连接状态
 * - bridge-status: Bridge 连接状态
 * - chat-stream: 流式聊天内容
 * - session-response: 会话操作响应
 */

import { useEffect, useRef, useState } from 'react';
import type { ReactRNPlugin } from '@remnote/plugin-sdk';
import type { ConnectionStatus } from '../ws-client';
import type { ChatMessage, MessageSegment, SessionInfo, StreamAccumulatorState } from '../types';

let _reqId = 0;
export function nextId(): string {
  return `req_${Date.now()}_${++_reqId}`;
}

export interface StoragePollingState {
  status: ConnectionStatus;
  bridgeStatus: 'unknown' | 'checking' | 'connected';
  bridgeMessage: string;
  messages: ChatMessage[];
  setMessages: React.Dispatch<React.SetStateAction<ChatMessage[]>>;
  sessions: SessionInfo[];
  setSessions: React.Dispatch<React.SetStateAction<SessionInfo[]>>;
  isStreaming: boolean;
  setIsStreaming: React.Dispatch<React.SetStateAction<boolean>>;
  currentSessionId: string | null;
  setCurrentSessionId: React.Dispatch<React.SetStateAction<string | null>>;
  activeStreamIdRef: React.MutableRefObject<string | null>;
  sendCommand: (cmd: Record<string, unknown>) => Promise<void>;
  sendSessionOp: (operation: string, payload?: Record<string, unknown>) => string;
  selectSession: (sessionId: string) => void;
}

export function useStoragePolling(plugin: ReactRNPlugin): StoragePollingState {
  const [status, setStatus] = useState<ConnectionStatus>('disconnected');
  const [bridgeStatus, setBridgeStatus] = useState<'unknown' | 'checking' | 'connected'>('checking');
  const [bridgeMessage, setBridgeMessage] = useState('');
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [isStreaming, setIsStreaming] = useState(false);
  const [sessions, setSessions] = useState<SessionInfo[]>([]);
  const [currentSessionId, setCurrentSessionId] = useState<string | null>(null);

  const activeStreamIdRef = useRef<string | null>(null);

  // 发送命令给 index.tsx → WS Client
  async function sendCommand(cmd: Record<string, unknown>) {
    await plugin.storage.setSession('chat-command', cmd);
  }

  // 发送会话请求
  function sendSessionOp(operation: string, payload: Record<string, unknown> = {}): string {
    const id = nextId();
    void sendCommand({ action: 'session_request', id, operation, payload });
    return id;
  }

  // 选择会话
  function selectSession(sessionId: string) {
    setCurrentSessionId(sessionId);
    setMessages([]);
    sendSessionOp('history', { sessionId });
  }

  // 处理流式累积状态
  function handleStreamAccumulator(acc: StreamAccumulatorState) {
    if (activeStreamIdRef.current && activeStreamIdRef.current !== acc.id) return;

    let content = (acc.segments || [])
      .filter((s) => s.type === 'text')
      .map((s) => s.content || '')
      .join('');

    let segments = [...(acc.segments || [])];

    if (acc.status === 'error' && acc.error) {
      content += `\n[错误: ${acc.error}]`;
      const lastSeg = segments[segments.length - 1];
      if (lastSeg && lastSeg.type === 'text') {
        segments[segments.length - 1] = {
          ...lastSeg,
          content: (lastSeg.content || '') + `\n[错误: ${acc.error}]`,
        };
      } else {
        segments.push({ type: 'text', content: `[错误: ${acc.error}]` });
      }
    }

    const updated: ChatMessage = {
      id: acc.id,
      role: 'assistant',
      content,
      segments,
    };

    setMessages((prev) => {
      const idx = prev.findIndex((m) => m.id === acc.id);
      if (idx >= 0) {
        const copy = [...prev];
        copy[idx] = updated;
        return copy;
      }
      return [...prev, updated];
    });

    if (acc.status === 'done' || acc.status === 'error') {
      setIsStreaming(false);
      activeStreamIdRef.current = null;
    }
  }

  // 处理会话响应
  function handleSessionResponse(resp: { id: string; result?: unknown; error?: string }) {
    if (resp.error) return;
    const result = resp.result;

    if (Array.isArray(result) && result.length > 0) {
      const first = result[0] as Record<string, unknown>;

      if ('role' in first) {
        const history = (result as Array<{ id: string; role: string; content: string }>).map(
          (m) => ({
            id: m.id,
            role: m.role as 'user' | 'assistant',
            content: m.content,
          }),
        );
        setMessages(history);
        return;
      }

      if ('title' in first) {
        const sessionList = result as SessionInfo[];
        setSessions(sessionList);
        if (!currentSessionId && sessionList.length > 0) {
          selectSession(sessionList[0].id);
        }
        return;
      }
    }

    if (Array.isArray(result) && result.length === 0) {
      return;
    }

    if (result && typeof result === 'object') {
      const r = result as Record<string, unknown>;

      if (r.event === 'title_updated') {
        const sid = r.sessionId as string;
        const title = r.title as string;
        setSessions((prev) =>
          prev.map((s) => (s.id === sid ? { ...s, title } : s)),
        );
        return;
      }

      if (r.id && r.title && r.createdAt) {
        const newSession: SessionInfo = {
          id: r.id as string,
          title: r.title as string,
          createdAt: r.createdAt as number,
        };
        setSessions((prev) => [newSession, ...prev]);
        selectSession(newSession.id);
        return;
      }

      if (r.ok === true) {
        sendSessionOp('list');
      }
    }
  }

  // 初始化：首次连接时加载会话列表（仅触发一次，避免与 delete 命令竞态）
  const initialListSentRef = useRef(false);
  useEffect(() => {
    if (status === 'connected' && !initialListSentRef.current) {
      initialListSentRef.current = true;
      sendSessionOp('list');
    }
    if (status !== 'connected') {
      initialListSentRef.current = false;
    }
  }, [status]);

  // 轮询 plugin.storage
  useEffect(() => {
    let active = true;

    async function poll() {
      if (!active) return;

      const s = await plugin.storage.getSession('chat-status');
      if (active) {
        const newStatus = (s as ConnectionStatus) ?? 'disconnected';
        setStatus(newStatus);
        if (newStatus !== 'connected') {
          setBridgeStatus('unknown');
          setBridgeMessage('');
        }
      }

      const bs = await plugin.storage.getSession('bridge-status');
      if (bs && typeof bs === 'object' && active) {
        const b = bs as { status: string; message?: string };
        const mapped = b.status === 'failed' ? 'checking' : b.status;
        setBridgeStatus(mapped as any);
        setBridgeMessage(b.message || '');
      }

      const stream = await plugin.storage.getSession('chat-stream');
      if (stream && typeof stream === 'object' && active) {
        const acc = stream as StreamAccumulatorState;
        handleStreamAccumulator(acc);
        if (acc.status === 'done' || acc.status === 'error') {
          await plugin.storage.setSession('chat-stream', null);
        }
      }

      const resp = await plugin.storage.getSession('session-response');
      if (resp && typeof resp === 'object' && active) {
        const r = resp as { id: string; result?: unknown; error?: string };
        handleSessionResponse(r);
        await plugin.storage.setSession('session-response', null);
      }
    }

    const timer = setInterval(poll, 150);
    poll();
    return () => {
      active = false;
      clearInterval(timer);
    };
  }, [plugin]); // eslint-disable-line react-hooks/exhaustive-deps

  return {
    status,
    bridgeStatus,
    bridgeMessage,
    messages,
    setMessages,
    sessions,
    setSessions,
    isStreaming,
    setIsStreaming,
    currentSessionId,
    setCurrentSessionId,
    activeStreamIdRef,
    sendCommand,
    sendSessionOp,
    selectSession,
  };
}
