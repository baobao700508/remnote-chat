"""上下文管理 — 历史截断与摘要生成。

策略：
1. Token 估算：len(text) / 4（对中英混合文本足够准确）
2. 消息数超过 summary_threshold 时，旧消息压缩为 LLM 生成的摘要
3. 最终上下文 = [system_prompt, summary(可选), 最近消息]，总量不超过 max_history_tokens
"""

from __future__ import annotations

from .models import Message, PreparedContext


def estimate_tokens(text: str) -> int:
    """粗略 token 估算 — 1 token ≈ 4 字符（适用于中英混合文本）。"""
    return max(1, len(text) // 4)


class ContextManager:
    """准备发送给 LLM 的聊天上下文，处理截断和摘要。"""

    def __init__(
        self,
        system_prompt: str,
        max_history_tokens: int = 8000,
        summary_threshold: int = 20,
    ) -> None:
        self._system_prompt = system_prompt
        self._max_history_tokens = max_history_tokens
        self._summary_threshold = summary_threshold

    @property
    def system_prompt(self) -> str:
        return self._system_prompt

    def prepare_messages(
        self,
        history: list[Message],
        existing_summary: str | None = None,
    ) -> PreparedContext:
        """构建发送给 LLM 的消息列表，按需截断。

        从最近的消息向前填充，直到 token 预算耗尽。
        不调用 LLM 做摘要 — 摘要由调用方在 needs_summary() 为 True 时另行触发。
        """
        result: list[dict[str, str]] = []
        system_tokens = estimate_tokens(self._system_prompt)
        budget = self._max_history_tokens - system_tokens

        # System prompt
        result.append({"role": "system", "content": self._system_prompt})

        summary_used = False
        was_truncated = False

        # 如有已生成的摘要，作为上下文前缀
        if existing_summary:
            summary_tokens = estimate_tokens(existing_summary)
            if summary_tokens < budget:
                result.append({
                    "role": "system",
                    "content": f"之前的对话摘要：\n{existing_summary}",
                })
                budget -= summary_tokens
                summary_used = True

        # 从最近消息向前填充
        reversed_msgs: list[dict[str, str]] = []
        used_tokens = 0

        for msg in reversed(history):
            msg_tokens = estimate_tokens(msg.content)
            if used_tokens + msg_tokens > budget:
                was_truncated = True
                break
            reversed_msgs.append({"role": msg.role, "content": msg.content})
            used_tokens += msg_tokens

        # 恢复时间序
        reversed_msgs.reverse()
        result.extend(reversed_msgs)

        total = system_tokens + used_tokens
        if summary_used and existing_summary:
            total += estimate_tokens(existing_summary)

        return PreparedContext(
            messages=result,
            total_tokens=total,
            was_truncated=was_truncated,
            summary_used=summary_used,
        )

    def needs_summary(
        self, message_count: int, existing_summary: str | None
    ) -> bool:
        """判断是否需要生成新的摘要。"""
        if message_count < self._summary_threshold:
            return False
        # 每 summary_threshold 条消息触发一次
        return message_count % self._summary_threshold == 0

    def build_summary_prompt(
        self,
        messages: list[Message],
        existing_summary: str | None = None,
    ) -> str:
        """构建让 LLM 生成摘要的 prompt。调用方将结果存入 session.summary。"""
        parts: list[str] = []

        if existing_summary:
            parts.append(f"已有摘要：\n{existing_summary}\n")

        parts.append("需要摘要的近期对话：")
        for msg in messages:
            role_label = "用户" if msg.role == "user" else "助手"
            content = msg.content[:2000] if len(msg.content) > 2000 else msg.content
            parts.append(f"{role_label}: {content}")

        parts.append(
            "\n请提供不超过 200 词的简洁摘要，聚焦于对话中的关键信息、决策和上下文。"
            "这些信息将用于维持后续对话的连贯性。"
        )

        return "\n".join(parts)
