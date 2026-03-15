/**
 * WebSocket Client — 连接 remnote-chat daemon
 *
 * 职责：
 * 1. 连接到 Python 守护进程的 WS Server
 * 2. 发送 hello 握手
 * 3. 响应 ping 心跳
 * 4. 发送 chat / session_request 消息
 * 5. 接收并分发 chat_stream / session_response 消息
 * 6. 断线后指数退避自动重连
 */

// ── 类型 ──

export type ConnectionStatus = 'disconnected' | 'connecting' | 'connected';

export interface ChatStreamEvent {
  type: 'chat_stream';
  id: string;
  event: 'text_delta' | 'tool_call' | 'tool_result' | 'done' | 'error';
  data: Record<string, unknown>;
}

export interface SessionResponseEvent {
  type: 'session_response';
  id: string;
  result?: unknown;
  error?: string;
}

export interface BridgeStatusEvent {
  type: 'bridge_status';
  status: 'checking' | 'connected' | 'failed';
  message?: string;
}

type IncomingMessage = ChatStreamEvent | SessionResponseEvent | BridgeStatusEvent | { type: 'ping' };

// ── 配置 ──

export interface ChatWsClientConfig {
  url: string;
  version: string;
  maxReconnectAttempts?: number;
  initialReconnectDelay?: number;
  maxReconnectDelay?: number;
  onStatusChange?: (status: ConnectionStatus) => void;
  onChatStream?: (event: ChatStreamEvent) => void;
  onSessionResponse?: (event: SessionResponseEvent) => void;
  onBridgeStatus?: (event: BridgeStatusEvent) => void;
}

// ── 实现 ──

export class ChatWsClient {
  private ws: WebSocket | null = null;
  private reconnectAttempts = 0;
  private reconnectTimeout: ReturnType<typeof setTimeout> | null = null;
  private status: ConnectionStatus = 'disconnected';
  private isShuttingDown = false;

  private config: Required<
    Omit<ChatWsClientConfig, 'onStatusChange' | 'onChatStream' | 'onSessionResponse' | 'onBridgeStatus'>
  > & {
    onStatusChange?: (status: ConnectionStatus) => void;
    onChatStream?: (event: ChatStreamEvent) => void;
    onSessionResponse?: (event: SessionResponseEvent) => void;
    onBridgeStatus?: (event: BridgeStatusEvent) => void;
  };

  constructor(config: ChatWsClientConfig) {
    this.config = {
      url: config.url,
      version: config.version,
      maxReconnectAttempts: config.maxReconnectAttempts ?? 10,
      initialReconnectDelay: config.initialReconnectDelay ?? 1000,
      maxReconnectDelay: config.maxReconnectDelay ?? 30000,
      onStatusChange: config.onStatusChange,
      onChatStream: config.onChatStream,
      onSessionResponse: config.onSessionResponse,
      onBridgeStatus: config.onBridgeStatus,
    };
  }

  private setStatus(newStatus: ConnectionStatus): void {
    if (this.status !== newStatus) {
      this.status = newStatus;
      this.config.onStatusChange?.(newStatus);
    }
  }

  connect(): void {
    if (this.ws?.readyState === WebSocket.OPEN || this.ws?.readyState === WebSocket.CONNECTING) {
      return;
    }

    this.isShuttingDown = false;
    this.setStatus('connecting');

    try {
      this.ws = new WebSocket(this.config.url);

      this.ws.onopen = () => {
        this.reconnectAttempts = 0;
        this.setStatus('connected');
        // 发送 hello
        this.ws?.send(JSON.stringify({ type: 'hello', version: this.config.version }));
      };

      this.ws.onmessage = (event) => {
        this.handleMessage(typeof event.data === 'string' ? event.data : String(event.data));
      };

      this.ws.onclose = () => {
        this.setStatus('disconnected');
        if (!this.isShuttingDown) {
          this.scheduleReconnect();
        }
      };

      this.ws.onerror = () => {
        // onclose 会紧接着触发
      };
    } catch {
      this.setStatus('disconnected');
      this.scheduleReconnect();
    }
  }

  private handleMessage(data: string): void {
    try {
      const msg = JSON.parse(data) as IncomingMessage;

      if (msg.type === 'ping') {
        this.ws?.send(JSON.stringify({ type: 'pong' }));
        return;
      }

      if (msg.type === 'chat_stream') {
        this.config.onChatStream?.(msg as ChatStreamEvent);
      } else if (msg.type === 'session_response') {
        this.config.onSessionResponse?.(msg as SessionResponseEvent);
      } else if (msg.type === 'bridge_status') {
        this.config.onBridgeStatus?.(msg as BridgeStatusEvent);
      }
    } catch {
      // 忽略解析错误
    }
  }

  private scheduleReconnect(): void {
    if (this.isShuttingDown) return;

    // 永不放弃重连，指数退避到 maxReconnectDelay 后保持该间隔
    const baseDelay = Math.min(
      this.config.initialReconnectDelay * Math.pow(2, this.reconnectAttempts),
      this.config.maxReconnectDelay,
    );
    const jitter = Math.random() * 0.3 * baseDelay;
    const delay = baseDelay + jitter;

    this.reconnectAttempts++;
    this.reconnectTimeout = setTimeout(() => this.connect(), delay);
  }

  /** 发送聊天消息 */
  sendChat(id: string, sessionId: string, message: string): void {
    this.send({ type: 'chat', id, sessionId, message });
  }

  /** 发送会话操作请求 */
  sendSessionRequest(id: string, operation: string, payload: Record<string, unknown> = {}): void {
    this.send({ type: 'session_request', id, operation, payload });
  }

  private send(data: unknown): void {
    if (this.ws?.readyState === WebSocket.OPEN) {
      this.ws.send(JSON.stringify(data));
    }
  }

  disconnect(): void {
    this.isShuttingDown = true;
    if (this.reconnectTimeout) {
      clearTimeout(this.reconnectTimeout);
      this.reconnectTimeout = null;
    }
    if (this.ws) {
      this.ws.close(1000, 'Plugin disconnect');
      this.ws = null;
    }
    this.setStatus('disconnected');
  }

  getStatus(): ConnectionStatus {
    return this.status;
  }
}
