/**
 * StreamAccumulator — 流式内容累积器
 *
 * 处理 text_delta / tool_call / tool_result / done / error 事件，
 * 管理 segments 累积（text 和 tool_calls 按事件顺序交替排列）。
 */

import type { MessageSegment, StreamAccumulatorState } from './types';
import type { ChatStreamEvent } from './ws-client';

export class StreamAccumulator {
  private state: StreamAccumulatorState | null = null;

  /**
   * 处理一个 chat_stream 事件，更新内部状态。
   * 返回当前累积状态的深拷贝（供写入 storage）。
   * 如果流已完成，内部状态自动清空。
   */
  process(event: ChatStreamEvent): StreamAccumulatorState {
    if (!this.state || this.state.id !== event.id) {
      this.state = { id: event.id, segments: [], status: 'streaming' };
    }

    switch (event.event) {
      case 'text_delta': {
        const text = (event.data.text as string) || '';
        const last = this.state.segments[this.state.segments.length - 1];
        if (last && last.type === 'text') {
          last.content = (last.content || '') + text;
        } else {
          this.state.segments.push({ type: 'text', content: text });
        }
        break;
      }
      case 'tool_call': {
        const call = {
          name: (event.data.name as string) || '',
          args: event.data.args as string,
          status: 'calling' as const,
        };
        const last = this.state.segments[this.state.segments.length - 1];
        if (last && last.type === 'tool_calls') {
          last.calls!.push(call);
        } else {
          this.state.segments.push({ type: 'tool_calls', calls: [call] });
        }
        break;
      }
      case 'tool_result': {
        const name = (event.data.name as string) || '';
        for (let i = this.state.segments.length - 1; i >= 0; i--) {
          const seg = this.state.segments[i];
          if (seg.type === 'tool_calls' && seg.calls) {
            const tc = seg.calls.find((t) => t.name === name && t.status === 'calling');
            if (tc) {
              tc.result = (event.data.result as string) || '';
              tc.status = 'done';
              break;
            }
          }
        }
        break;
      }
      case 'done':
        this.state.status = 'done';
        break;
      case 'error':
        this.state.status = 'error';
        this.state.error = (event.data.error as string) || '未知错误';
        break;
    }

    // 深拷贝供外部使用
    const snapshot: StreamAccumulatorState = {
      id: this.state.id,
      segments: this.state.segments.map((seg) =>
        seg.type === 'text'
          ? { type: 'text' as const, content: seg.content }
          : { type: 'tool_calls' as const, calls: seg.calls?.map((c) => ({ ...c })) },
      ),
      status: this.state.status,
      error: this.state.error,
    };

    if (this.state.status === 'done' || this.state.status === 'error') {
      this.state = null;
    }

    return snapshot;
  }
}
