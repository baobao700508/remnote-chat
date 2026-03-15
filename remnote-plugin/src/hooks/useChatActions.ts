/**
 * useChatActions — 用户操作（send / newSession / delete / rename）
 *
 * 封装用户交互的动作函数，减少 chat_widget.tsx 的逻辑密度。
 */

import { useState } from 'react';
import type { ChatMessage, SessionInfo } from '../types';
import { nextId } from './useStoragePolling';

export interface ChatActionsParams {
  isStreaming: boolean;
  currentSessionId: string | null;
  sessions: SessionInfo[];
  activeStreamIdRef: React.MutableRefObject<string | null>;
  setMessages: React.Dispatch<React.SetStateAction<ChatMessage[]>>;
  setIsStreaming: React.Dispatch<React.SetStateAction<boolean>>;
  setSessions: React.Dispatch<React.SetStateAction<SessionInfo[]>>;
  setCurrentSessionId: React.Dispatch<React.SetStateAction<string | null>>;
  sendCommand: (cmd: Record<string, unknown>) => Promise<void>;
  sendSessionOp: (operation: string, payload?: Record<string, unknown>) => string;
  selectSession: (sessionId: string) => void;
}

export function useChatActions(params: ChatActionsParams) {
  const {
    isStreaming,
    currentSessionId,
    sessions,
    activeStreamIdRef,
    setMessages,
    setIsStreaming,
    setSessions,
    setCurrentSessionId,
    sendCommand,
    sendSessionOp,
    selectSession,
  } = params;

  const [input, setInput] = useState('');
  const [showSessionList, setShowSessionList] = useState(false);
  const [editingSessionId, setEditingSessionId] = useState<string | null>(null);
  const [editingTitle, setEditingTitle] = useState('');

  function handleSend() {
    if (!input.trim() || isStreaming || !currentSessionId) return;

    const userMsg: ChatMessage = {
      id: nextId(),
      role: 'user',
      content: input.trim(),
    };
    setMessages((prev) => [...prev, userMsg]);

    const chatId = nextId();
    activeStreamIdRef.current = chatId;
    setIsStreaming(true);

    void sendCommand({
      action: 'chat',
      id: chatId,
      sessionId: currentSessionId,
      message: input.trim(),
    });

    setInput('');
  }

  function handleNewSession() {
    sendSessionOp('create', { title: 'New Chat' });
    setShowSessionList(false);
  }

  function handleDeleteSession(sessionId: string) {
    sendSessionOp('delete', { sessionId });
    if (currentSessionId === sessionId) {
      const remaining = sessions.filter((s) => s.id !== sessionId);
      if (remaining.length > 0) {
        selectSession(remaining[0].id);
      } else {
        setCurrentSessionId(null);
        setMessages([]);
      }
    }
    setSessions((prev) => prev.filter((s) => s.id !== sessionId));
  }

  function startRename(sessionId: string, currentTitle: string) {
    setEditingSessionId(sessionId);
    setEditingTitle(currentTitle);
  }

  function commitRename(sessionId: string) {
    const trimmed = editingTitle.trim();
    if (trimmed) {
      sendSessionOp('rename', { sessionId, title: trimmed });
      setSessions((prev) =>
        prev.map((s) => (s.id === sessionId ? { ...s, title: trimmed } : s)),
      );
    }
    setEditingSessionId(null);
  }

  function cancelRename() {
    setEditingSessionId(null);
  }

  return {
    input,
    setInput,
    showSessionList,
    setShowSessionList,
    editingSessionId,
    editingTitle,
    setEditingTitle,
    handleSend,
    handleNewSession,
    handleDeleteSession,
    startRename,
    commitRename,
    cancelRename,
  };
}
