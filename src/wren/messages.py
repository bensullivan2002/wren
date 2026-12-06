"""Wren's own, provider-neutral conversation types.

Every model provider (Anthropic, OpenAI, a local model...) has its own JSON
shape for messages. The rest of Wren never sees those shapes: it only works
with the small dataclasses in this file. Each provider translates to and from
them at its boundary. That translation is what makes the model "swappable".

The structure mirrors how modern chat APIs think about a conversation:

    conversation = list[Message]
    Message      = a role ("user" or "assistant") + a list of content blocks
    Block        = TextBlock | ToolUseBlock | ToolResultBlock | ReasoningBlock

Tool blocks were defined in step 1, before anything used them, because they
decide the *shape* of a message (content is a list of blocks, not a string),
and shapes are the most expensive thing to change later. Step 2 put them to work.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Literal

Role = Literal["user", "assistant"]


@dataclass
class TextBlock:
    text: str


@dataclass
class ToolUseBlock:
    id: str
    name: str
    input: dict[str, Any]


@dataclass
class ToolResultBlock:
    tool_use_id: str
    content: str
    is_error: bool = False


@dataclass
class ReasoningBlock:
    provider: str
    data: dict[str, Any]


Block = TextBlock | ToolUseBlock | ToolResultBlock | ReasoningBlock


@dataclass
class Message:
    role: Role
    content: list[Block]

    @classmethod
    def user(cls, text: str) -> Message:
        return cls("user", [TextBlock(text)])

    @classmethod
    def assistant(cls, text: str) -> Message:
        return cls("assistant", [TextBlock(text)])

    @property
    def text(self) -> str:
        return "".join(b.text for b in self.content if isinstance(b, TextBlock))

    @property
    def tool_uses(self) -> list[ToolUseBlock]:
        return [b for b in self.content if isinstance(b, ToolUseBlock)]

    @property
    def tool_results(self) -> list[ToolResultBlock]:
        return [b for b in self.content if isinstance(b, ToolResultBlock)]


def history_problems(messages: list[Message]) -> list[str]:
    problems = []
    if not messages:
        return problems
    if messages[0].role != "user":
        problems.append("the conversation must start with a user message")
    if messages[-1].role != "assistant":
        problems.append(
            "between turns, the conversation must end with an assistant message"
        )
    for i, message in enumerate(messages):
        if not message.content:
            problems.append(f"message {i} has no content")
        if i and message.role == messages[i - 1].role:
            problems.append(
                f"messages {i - 1} and {i} are both from the {message.role}"
            )
        asked = [b.id for b in message.tool_uses]
        if asked:
            following = messages[i + 1] if i + 1 < len(messages) else None
            answered = (
                [b.tool_use_id for b in following.tool_results] if following else []
            )
            if sorted(asked) != sorted(answered):
                problems.append(
                    f"message {i} asks for tools {asked} but the next message answers {answered}"
                )
    return problems


@dataclass
class ToolSpec:
    name: str
    description: str
    input_schema: dict[str, Any]


StopReason = Literal[
    "end_turn", "max_tokens", "tool_use", "stop_sequence", "refusal", "other"
]


@dataclass
class Usage:
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0
    thinking_tokens: int = 0

    @property
    def sent_tokens(self) -> int:
        return self.input_tokens + self.cache_read_tokens + self.cache_write_tokens

    def __add__(self, other: Usage) -> Usage:
        return Usage(
            self.input_tokens + other.input_tokens,
            self.output_tokens + other.output_tokens,
            self.cache_read_tokens + other.cache_read_tokens,
            self.cache_write_tokens + other.cache_write_tokens,
            self.thinking_tokens + other.thinking_tokens,
        )


@dataclass(frozen=True)
class Prices:
    input: Decimal
    output: Decimal
    cache_read: Decimal
    cache_write: Decimal
    long_prompt_over: int | None = None
    long_prompt: Prices | None = None

    def cost(self, usage: Usage) -> Decimal | None:
        if (
            self.long_prompt_over is not None
            and usage.sent_tokens > self.long_prompt_over
        ):
            return self.long_prompt.cost(usage) if self.long_prompt else None
        return (
            usage.input_tokens * self.input
            + usage.output_tokens * self.output
            + usage.cache_read_tokens * self.cache_read
            + usage.cache_write_tokens * self.cache_write
        ) / 1_000_000


@dataclass
class TextDelta:
    text: str


@dataclass
class Completed:
    message: Message
    stop_reason: StopReason
    usage: Usage
    model: str = ""
    effort_sent: str | None = None
    effort_reported: str | None = None


StreamEvent = TextDelta | Completed
