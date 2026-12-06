"""The OpenAI provider: translates Wren's neutral types to and from OpenAI's
Responses API.

This is Wren's second real provider, and the test of a claim made in step 1:
that keeping Wren's own message types would make the model swappable. Nothing
outside this file changed to make GPT models work. What's in it is worth
reading beside providers/anthropic.py, because the two APIs describe the
same conversation in different shapes.

    Claude (Messages API)              OpenAI (Responses API)
    --------------------------------   ----------------------------------------
    a list of MESSAGES, each a role    a flat list of ITEMS, of several kinds
    and a list of content blocks

    assistant message containing a     a "function_call" item, on its own
    tool_use block

    user message containing a          a "function_call_output" item, on its
    tool_result block                  own, belonging to nobody

    thinking blocks inside the         "reasoning" items in the list, before
    assistant message                  the items they led to

    system prompt: `system`            system prompt: `instructions`
    tool arguments: a JSON object      tool arguments: a STRING containing JSON
    asks for caching explicitly        caches by itself

So `to_input_items` flattens Wren's messages into items, and
`from_response` gathers one response's items back into a single assistant
message. Order is kept both ways, which matters: a reasoning item has to be
followed by the item it produced.

We keep the conversation ourselves and send all of it each time
(`store=False`), as with Claude. OpenAI can also keep it on its servers and
take just an id; that would make this provider work differently from every
other part of Wren, which assumes the history lives in `agent.messages`.

There are two ways to pay, chosen when Wren starts (config.AUTH_ROUTES): an
API key, or your ChatGPT plan after `wren login`. Same model, same API,
same translation; the plan route's own rules are in openai_plan.py, and
`plan` below is what switches it on.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Generator, Sequence
from decimal import Decimal
from typing import Any

import openai

from wren.messages import (
    Block,
    Completed,
    Message,
    Prices,
    ReasoningBlock,
    StopReason,
    StreamEvent,
    TextBlock,
    TextDelta,
    ToolResultBlock,
    ToolSpec,
    ToolUseBlock,
    Usage,
)

EFFORT_LEVELS = ("none", "minimal", "low", "medium", "high", "xhigh", "max")

DEFAULT_EFFORT_SOURCE = (
    "per OpenAI's documentation, October 2026; not measured from a response"
)
DOCUMENTED_DEFAULT_EFFORT = {
    "gpt-5.5": "medium",
    "gpt-5.6": "medium",
    "gpt-6.1-sol": "medium",
    "gpt-6-sol": "medium",
    "gpt-6-luna": "medium",
}

PRICES_SOURCE = (
    "https://developers.openai.com/api/docs/pricing, checked 12 October 2026"
)
LONG_PROMPT = 272_000


def _usd(
    input: str, cached_input: str, cache_writes: str, output: str, **long_prompt: Any
) -> Prices:
    return Prices(
        input=Decimal(input),
        output=Decimal(output),
        cache_read=Decimal(cached_input),
        cache_write=Decimal(cache_writes),
        **long_prompt,
    )


DOCUMENTED_PRICES: dict[str, Prices] = {
    "gpt-6-astra": _usd(
        "10",
        "1",
        "12.50",
        "50",
        long_prompt_over=LONG_PROMPT,
        long_prompt=_usd("20", "2", "25", "75"),
    ),
    "gpt-6.1-sol": _usd(
        "2",
        "0.10",
        "2.50",
        "10",
        long_prompt_over=LONG_PROMPT,
        long_prompt=_usd("4", "0.20", "5", "15"),
    ),
    "gpt-6-luna": _usd(
        "0.10",
        "0.01",
        "0.125",
        "0.50",
        long_prompt_over=LONG_PROMPT,
        long_prompt=_usd("0.20", "0.02", "0.25", "0.75"),
    ),
    "gpt-5.6-sol": _usd(
        "4",
        "0.40",
        "5",
        "20",
        long_prompt_over=LONG_PROMPT,
        long_prompt=_usd("8", "0.80", "10", "30"),
    ),
    "gpt-6-sol": _usd("2", "0.20", "2.50", "10"),
    "gpt-5.6-terra": _usd("2", "0.20", "2.50", "12"),
    "gpt-5.6-luna": _usd("0.20", "0.02", "0.25", "1.20"),
    "gpt-5.5": _usd("5", "0.50", "5", "30", long_prompt_over=LONG_PROMPT),
    "gpt-5.4": _usd("2.50", "0.25", "2.50", "15", long_prompt_over=LONG_PROMPT),
}

CONTEXT_WINDOW_SOURCE = "per OpenAI's model pages, https://developers.openai.com/api/docs/models, checked 12 October 2026"
DOCUMENTED_CONTEXT_WINDOWS: dict[str, int] = {
    "gpt-6-astra": 1_050_000,
    "gpt-6.1-sol": 1_050_000,
    "gpt-6-sol": 1_050_000,
    "gpt-6-luna": 1_050_000,
    "gpt-5.6-sol": 1_050_000,
    "gpt-5.6-terra": 1_050_000,
    "gpt-5.6-luna": 1_050_000,
    "gpt-5.6": 1_050_000,
    "gpt-5.5": 1_050_000,
    "gpt-5.4": 1_050_000,
}

_NOT_CHAT = (
    "embedding",
    "whisper",
    "tts",
    "audio",
    "realtime",
    "transcribe",
    "image",
    "dall-e",
    "sora",
    "moderation",
)


class OpenAIProvider:
    name = "openai"
    default_effort_source = DEFAULT_EFFORT_SOURCE

    def __init__(
        self,
        model: str,
        client: Any = None,
        effort: str | None = None,
        plan: Any = None,
        plan_client: Callable[[str], Any] | None = None,
    ) -> None:
        self.model = model
        self.effort = effort
        self.plan = plan
        if plan is None:
            self.billing = "API key"
            self.client = client if client is not None else openai.OpenAI()
        else:
            from wren.providers import openai_plan

            self.billing = "ChatGPT plan"
            self.client = None
            self._plan_client = plan_client or openai_plan.make_client

    @property
    def billing_note(self) -> str:
        if self.plan is None:
            return "your OpenAI API key (OPENAI_API_KEY), billed to your API account"
        from wren.providers.openai_plan import USAGE_SETTINGS_URL

        try:
            who = self.plan.credentials().email or "your ChatGPT account"
        except Exception:  # noqa: BLE001 - signed out since: say so, don't fail /usage
            who = "a ChatGPT sign-in that's no longer there"
        return (
            f"your ChatGPT plan, signed in as {who}. It shares your plan's limits with "
            f"ChatGPT and other apps; see {USAGE_SETTINGS_URL}"
        )

    def models(self) -> list[str]:
        if self.plan is not None:
            from wren.providers.openai_plan import list_models

            return list_models(self._plan_client(self.plan.access_token()))
        assert self.client is not None  # noqa: S101 - API-key route has a client
        ids = [model.id for model in self.client.models.list()]
        chat = [
            i
            for i in ids
            if i.startswith(("gpt-", "o")) and not any(part in i for part in _NOT_CHAT)
        ]
        return sorted(chat, reverse=True)

    def efforts(self) -> list[str]:
        return list(EFFORT_LEVELS)

    def default_effort(self) -> str | None:
        if self.model in DOCUMENTED_DEFAULT_EFFORT:
            return DOCUMENTED_DEFAULT_EFFORT[self.model]
        return "medium" if self.model.startswith("gpt-5.6-") else None

    def prices(self) -> Prices | None:
        if self.plan is not None:
            return None
        return DOCUMENTED_PRICES.get(self.model)

    def context_window(self) -> int | None:
        return DOCUMENTED_CONTEXT_WINDOWS.get(self.model)

    context_window_source = CONTEXT_WINDOW_SOURCE

    def stream(
        self,
        *,
        system: str,
        messages: list[Message],
        tools: Sequence[ToolSpec] = (),
        max_tokens: int,
    ) -> Generator[StreamEvent, None, None]:
        if self.plan is not None:
            yield from self._stream_on_plan(system, messages, tools)
            return
        request: dict[str, Any] = {
            "model": self.model,
            "input": to_input_items(messages),
            "max_output_tokens": max_tokens,
            "store": False,
            "include": ["reasoning.encrypted_content"],
        }
        if system:
            request["instructions"] = system
        if tools:
            request["tools"] = to_api_tools(tools)
        if self.effort:
            request["reasoning"] = {"effort": self.effort}

        assert self.client is not None  # noqa: S101 - API-key route has a client
        with self.client.responses.stream(**request) as stream:
            for event in stream:
                if event.type == "response.output_text.delta":
                    yield TextDelta(event.delta)
            final = stream.get_final_response()

        yield _completed(final, request)

    def _stream_on_plan(
        self, system: str, messages: list[Message], tools: Sequence[ToolSpec]
    ) -> Generator[StreamEvent, None, None]:
        from wren.providers import openai_plan

        client = self._plan_client(self.plan.access_token())
        request = openai_plan.build_request(
            model=self.model,
            effort=self.effort,
            system=system,
            messages=messages,
            tools=tools,
        )
        try:
            with client.responses.create(**request) as events:
                final = yield from openai_plan.read_stream(events)
        except openai.APIError as e:
            raise openai_plan.explain(e) from e
        yield _completed(final, request)


def _completed(final: Any, request: dict[str, Any]) -> Completed:
    message = from_response(final)
    return Completed(
        message=message,
        stop_reason=_stop_reason(final, message),
        usage=_usage(final.usage),
        model=final.model,
        effort_sent=request.get("reasoning", {}).get("effort"),
        effort_reported=getattr(getattr(final, "reasoning", None), "effort", None),
    )


def to_api_tools(tools: Sequence[ToolSpec]) -> list[dict[str, Any]]:
    return [
        {
            "type": "function",
            "name": t.name,
            "description": t.description,
            "parameters": t.input_schema,
            # D155: said outright: left out, the API makes optional arguments nullable, which Wren's tools refuse.
            "strict": False,
        }
        for t in tools
    ]


def to_input_items(messages: list[Message]) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    for message in messages:
        for block in message.content:
            item = _block_to_item(block, message.role)
            if item is not None:
                items.append(item)
    return items


def _block_to_item(block: Block, role: str) -> dict[str, Any] | None:
    if isinstance(block, TextBlock):
        return {"role": role, "content": block.text}
    if isinstance(block, ToolUseBlock):
        return {
            "type": "function_call",
            "call_id": block.id,
            "name": block.name,
            "arguments": json.dumps(block.input),
        }
    if isinstance(block, ToolResultBlock):
        return {
            "type": "function_call_output",
            "call_id": block.tool_use_id,
            "output": block.content,
        }
    if isinstance(block, ReasoningBlock):
        return block.data if block.provider == OpenAIProvider.name else None
    raise TypeError(f"unknown block type: {type(block).__name__}")


def from_response(response: Any) -> Message:
    blocks: list[Block] = []
    for item in response.output:
        if item.type == "message":
            for part in item.content:
                if part.type == "output_text" and part.text:
                    blocks.append(TextBlock(part.text))
                elif part.type == "refusal":
                    blocks.append(TextBlock(part.refusal))
        elif item.type == "function_call":
            blocks.append(
                ToolUseBlock(
                    id=item.call_id, name=item.name, input=_arguments(item.arguments)
                )
            )
        elif item.type == "reasoning":
            blocks.append(
                ReasoningBlock(
                    OpenAIProvider.name, item.model_dump(mode="json", exclude_none=True)
                )
            )
    return Message("assistant", blocks)


def _arguments(raw: str) -> dict[str, Any]:
    try:
        parsed = json.loads(raw or "{}")
    except json.JSONDecodeError:
        return {"invalid_json_arguments": raw[:200]}
    return parsed if isinstance(parsed, dict) else {"invalid_json_arguments": raw[:200]}


def _stop_reason(response: Any, message: Message) -> StopReason:
    if response.status == "incomplete":
        reason = getattr(response.incomplete_details, "reason", None)
        if reason == "max_output_tokens":
            return "max_tokens"
        return "refusal" if reason == "content_filter" else "other"
    if response.status not in ("completed", None):
        return "other"
    return "tool_use" if message.tool_uses else "end_turn"


def _usage(api_usage: Any) -> Usage:
    if api_usage is None:
        return Usage()
    cached = getattr(api_usage.input_tokens_details, "cached_tokens", None) or 0
    written = getattr(api_usage.input_tokens_details, "cache_write_tokens", None) or 0
    return Usage(
        input_tokens=max(api_usage.input_tokens - cached - written, 0),
        output_tokens=api_usage.output_tokens,
        cache_read_tokens=cached,
        cache_write_tokens=written,
        thinking_tokens=getattr(
            api_usage.output_tokens_details, "reasoning_tokens", None
        )
        or 0,
    )
