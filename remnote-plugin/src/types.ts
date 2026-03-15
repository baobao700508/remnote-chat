/**
 * 共享类型定义 — Plugin 各模块共用的数据结构
 */

export interface ToolCallInfo {
  name: string;
  args?: string;
  result?: string;
  status: 'calling' | 'done';
}

export interface MessageSegment {
  type: 'text' | 'tool_calls';
  content?: string;
  calls?: ToolCallInfo[];
}

export interface ChatMessage {
  id: string;
  role: 'user' | 'assistant';
  content: string;
  segments?: MessageSegment[];
}

export interface SessionInfo {
  id: string;
  title: string;
  createdAt?: number;
  updatedAt?: number;
  messageCount?: number;
}

export interface StreamAccumulatorState {
  id: string;
  segments: MessageSegment[];
  status: 'streaming' | 'done' | 'error';
  error?: string;
}
