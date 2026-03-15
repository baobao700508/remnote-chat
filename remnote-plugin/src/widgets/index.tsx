import { declareIndexPlugin, type ReactRNPlugin, WidgetLocation } from '@remnote/plugin-sdk';
import '../style.css';
import '../index.css';
import { SETTING_WS_URL, DEFAULT_WS_URL, PLUGIN_VERSION } from '../settings';
import {
  ChatWsClient,
  type ChatStreamEvent,
  type SessionResponseEvent,
  type BridgeStatusEvent,
} from '../ws-client';
import { StreamAccumulator } from '../stream-accumulator';

let wsClient: ChatWsClient | null = null;
const accumulator = new StreamAccumulator();

async function onActivate(plugin: ReactRNPlugin) {
  // 注册设置
  await plugin.settings.registerStringSetting({
    id: SETTING_WS_URL,
    title: 'Chat Daemon WS URL',
    description: '守护进程 WebSocket 地址（默认 ws://127.0.0.1:3010）',
    defaultValue: DEFAULT_WS_URL,
  });

  // 注册 Chat Widget（右侧边栏）
  await plugin.app.registerWidget('chat_widget', WidgetLocation.RightSidebar, {
    dimensions: { height: 'auto', width: '100%' },
    widgetTabIcon: 'https://cdn.jsdelivr.net/npm/lucide-static@0.460.0/icons/message-circle.svg',
  });

  // 读取设置
  const wsUrl =
    (await plugin.settings.getSetting<string>(SETTING_WS_URL)) || DEFAULT_WS_URL;

  // 建立 WS 连接
  wsClient = new ChatWsClient({
    url: wsUrl,
    version: PLUGIN_VERSION,
    maxReconnectAttempts: 10,
    initialReconnectDelay: 1000,
    maxReconnectDelay: 30000,
    onStatusChange: (status) => {
      void plugin.storage.setSession('chat-status', status);
    },
    onChatStream: (event: ChatStreamEvent) => {
      const snapshot = accumulator.process(event);
      void plugin.storage.setSession('chat-stream', snapshot);
    },
    onSessionResponse: (event: SessionResponseEvent) => {
      void plugin.storage.setSession('session-response', event);
    },
    onBridgeStatus: (event: BridgeStatusEvent) => {
      void plugin.storage.setSession('bridge-status', {
        status: event.status,
        message: event.message || '',
      });
    },
  });

  wsClient.connect();

  // 轮询 chat-command（widget 写入的命令）
  const pollInterval = setInterval(async () => {
    const cmd = await plugin.storage.getSession('chat-command');
    if (!cmd || typeof cmd !== 'object') return;

    const command = cmd as Record<string, unknown>;
    const action = command.action as string | undefined;
    if (!action) return;

    // 清除命令（防止重复执行）
    await plugin.storage.setSession('chat-command', null);

    if (action === 'chat' && wsClient) {
      wsClient.sendChat(
        command.id as string,
        command.sessionId as string,
        command.message as string,
      );
    } else if (action === 'session_request' && wsClient) {
      wsClient.sendSessionRequest(
        command.id as string,
        command.operation as string,
        (command.payload as Record<string, unknown>) || {},
      );
    }
  }, 200);

  // 存储 interval ID 以便 onDeactivate 清理
  (plugin as any).__chatPollInterval = pollInterval;
}

async function onDeactivate(plugin: ReactRNPlugin) {
  const interval = (plugin as any).__chatPollInterval;
  if (interval) clearInterval(interval);
  wsClient?.disconnect();
  wsClient = null;
}

declareIndexPlugin(onActivate, onDeactivate);
