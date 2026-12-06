"""The agent: owns the conversation and runs the agent loop.

Two facts shape this class.

1. The model API is *stateless*: it remembers nothing between calls. The
   harness sends the entire conversation every time, so the agent's memory is
   just `self.messages`, a list.

2. The model can't *do* anything. It can only ask. When it wants a tool, its
   reply ends with stop reason "tool_use" and contains tool_use blocks. The
   agent runs those tools, appends the results to the conversation, and calls
   the model again. Round and round, until a reply asks for nothing. That
   cycle is the agent loop:

       call the model ──▶ did it ask for tools? ── no ──▶ the turn is done
             ▲                     │ yes
             └── send the results ◀┘ run them

A third fact arrives with long conversations.

3. Because everything is re-sent every time, the conversation's size is a
   running cost: a file read once is paid for again on every later call.
   And it can't grow for ever: each model has a context window, the most
   it can take in one request. So the agent keeps track of how big the
   conversation has become, and when it nears the window (the budget: see
   `context_budget`), asks the model to summarise it and carries on from
   the summary. That's compaction: see `compact`.

The agent knows nothing about terminals. It yields events, and whoever is
driving it (a front end) decides how to show them.
"""

from __future__ import annotations

import itertools
from collections.abc import Callable, Generator
from contextlib import closing
from dataclasses import dataclass, field

from wren.config import API_KEY, COMPACTION_MARGIN, DEFAULT_MAX_STEPS
from wren.messages import (
    Completed,
    Message,
    TextBlock,
    TextDelta,
    ToolResultBlock,
    ToolUseBlock,
    Usage,
    history_problems,
)
from wren.prompts import COMPACT_PROMPT, COMPACTED_NOTE
from wren.providers import Provider
from wren.sessions import Journal
from wren.tools import ToolRegistry, ToolResult

INTERRUPTED_NOTE = (
    "[The user interrupted this turn here. Everything above really happened; "
    "anything not shown above was not done.]"
)
ERROR_NOTE = (
    "[This turn stopped here because of an error outside the conversation: {error}. "
    "Everything above really happened; anything not shown above was not done.]"
)
NOT_RUN = "Not run: the turn was stopped before this tool started."
CUT_SHORT = "The turn was stopped while this tool was running. It may have partly completed: check before relying on it."
RESUMED_NOTE = (
    "[This conversation was saved while a turn was still in progress, and has now been "
    "reopened. Everything above really happened; anything not shown above was not done.]"
)
NEVER_RECORDED = (
    "No result was recorded for this tool: Wren closed while it was pending. "
    "It may or may not have run: check before relying on it."
)

STEP_LIMIT_NOTE = (
    "[Wren stopped this turn after {steps} model calls, its limit for one turn. "
    "The work so far is above; the user can say 'continue' to carry on.]"
)


@dataclass
class ToolStarted:
    call: ToolUseBlock


@dataclass
class ToolFinished:
    call: ToolUseBlock
    result: ToolResult


@dataclass
class TurnFinished:
    usage: Usage
    steps: int
    hit_step_limit: bool = False


@dataclass
class CompactionStarted:
    automatic: bool


@dataclass
class Compacted:
    before_tokens: int
    after_tokens: int
    error: str = ""
    usage: Usage = field(default_factory=Usage)


AgentEvent = (
    TextDelta
    | Completed
    | ToolStarted
    | ToolFinished
    | TurnFinished
    | CompactionStarted
    | Compacted
)


class Agent:
    def __init__(
        self,
        provider: Provider,
        system_prompt: str | Callable[[], str],
        max_tokens: int,
        tools: ToolRegistry | None = None,
        max_steps: int = DEFAULT_MAX_STEPS,
        context_cap: int | None = None,
        auth: str = API_KEY,
    ) -> None:
        self.provider = provider
        self.auth = auth
        self._build_system_prompt = system_prompt if callable(system_prompt) else None
        self.system_prompt: str = (
            system_prompt() if callable(system_prompt) else system_prompt
        )
        self.max_tokens = max_tokens
        self.tools = tools if tools is not None else ToolRegistry()
        self.max_steps = max_steps
        self.context_cap = context_cap
        self._window: tuple[tuple[str, str], int | None] | None = None
        self.messages: list[Message] = []
        self.usage = Usage()
        self.context_tokens = 0
        self.answered_by = ""
        self._models_used: dict[str, str] = {}
        self.last_call: Completed | None = None

        self.journal: Journal | None = None

        self._partial_text = ""
        self._results: list[ToolResultBlock] = []
        self._running: str | None = None

    def run_turn(self, user_text: str) -> Generator[AgentEvent, None, None]:
        self.look_up_context_window()
        if self.context_budget and self.context_tokens >= self.context_budget:
            yield from self.compact(automatic=True)

        self._add(Message.user(user_text))
        try:
            finished = yield from self._loop()
        # D150: BaseException, so Ctrl-C and the UI closing the turn are tidied too.
        except BaseException as stopped_by:
            self._close_unfinished_turn(stopped_by)
            raise
        yield finished

    def _add(self, message: Message) -> None:
        self.messages.append(message)
        if self.journal is not None:
            self.journal.append(message)

    def _close_unfinished_turn(self, stopped_by: BaseException) -> None:
        if isinstance(stopped_by, Exception):
            reason = (
                str(stopped_by).splitlines()[0]
                if str(stopped_by)
                else type(stopped_by).__name__
            )
            note = ERROR_NOTE.format(error=reason[:200])
        else:
            note = INTERRUPTED_NOTE
        finished = {result.tool_use_id: result for result in self._results}
        self._tie_off(note, finished, running=self._running, said=self._partial_text)
        self._partial_text = ""

    def _tie_off(
        self,
        note: str,
        finished: dict[str, ToolResultBlock],
        running: str | None = None,
        said: str = "",
        not_run: str = NOT_RUN,
    ) -> None:
        last = self.messages[-1]
        if last.role == "assistant" and not last.tool_uses:
            return

        if last.role == "assistant":
            answers = []
            for call in last.tool_uses:
                unfinished = CUT_SHORT if call.id == running else not_run
                answers.append(
                    finished.get(call.id)
                    or ToolResultBlock(call.id, unfinished, is_error=True)
                )
            self._add(Message("user", answers))

        said = said.rstrip()
        self._add(Message.assistant(f"{said}\n\n{note}" if said else note))

    def _loop(self) -> Generator[AgentEvent, None, TurnFinished]:
        turn_usage = Usage()
        steps = range(1, self.max_steps + 1) if self.max_steps else itertools.count(1)
        for step in steps:
            completed = yield from self._call_model()
            turn_usage += completed.usage
            self.usage += completed.usage

            self.context_tokens = (
                completed.usage.sent_tokens + completed.usage.output_tokens
            )
            self.answered_by = completed.model
            self.last_call = completed
            if self.journal is not None:
                self.journal.spent(completed.usage, self.context_tokens)

            reply = completed.message
            if not reply.text and not reply.tool_uses:
                reply.content.append(TextBlock("(no reply)"))
            self._add(reply)
            self._partial_text = ""

            # D150: not stop_reason: a reply cut off by max_tokens can still hold a tool request.
            if not reply.tool_uses:
                return TurnFinished(turn_usage, step)

            results = yield from self._run_tools(reply.tool_uses)
            self._add(Message("user", [*results]))

        self._add(Message.assistant(STEP_LIMIT_NOTE.format(steps=self.max_steps)))
        return TurnFinished(turn_usage, self.max_steps, hit_step_limit=True)

    def _call_model(self) -> Generator[AgentEvent, None, Completed]:
        completed: Completed | None = None
        self._partial_text = ""
        events = self.provider.stream(
            system=self.system_prompt,
            messages=self.messages,
            tools=self.tools.specs(),
            max_tokens=self.max_tokens,
        )
        with closing(events):
            for event in events:
                if isinstance(event, TextDelta):
                    self._partial_text += event.text
                elif isinstance(event, Completed):
                    completed = event
                yield event
        if completed is None:
            raise RuntimeError("provider stream ended without a Completed event")
        return completed

    def _run_tools(
        self, calls: list[ToolUseBlock]
    ) -> Generator[AgentEvent, None, list[ToolResultBlock]]:
        self._results = []
        for call in calls:
            yield ToolStarted(call)
            self._running = call.id
            result = self.tools.run(call.name, call.input)
            self._results.append(
                ToolResultBlock(call.id, result.content, result.is_error)
            )
            self._running = None
            yield ToolFinished(call, result)
        return self._results

    def look_up_context_window(self) -> None:
        model = (self.provider.name, self.provider.model)
        if self._window is not None and self._window[0] == model:
            return
        try:
            window = self.provider.context_window()
        except Exception:  # noqa: BLE001 - any failure leaves the window unknown
            return
        if (
            self.provider.name,
            self.provider.model,
        ) == model:
            self._window = (model, window)

    @property
    def context_window_checked(self) -> bool:
        return self._window is not None and self._window[0] == (
            self.provider.name,
            self.provider.model,
        )

    @property
    def context_window(self) -> int | None:
        found = self._window
        if found is None or found[0] != (self.provider.name, self.provider.model):
            return None
        return found[1]

    @property
    def context_budget(self) -> int:
        if self.context_cap == 0:
            return 0
        budgets = []
        window = self.context_window
        if window:
            available = window - self.max_tokens - int(window * COMPACTION_MARGIN)
            if available > 0:
                budgets.append(available)
        if self.context_cap:
            budgets.append(self.context_cap)
        return min(budgets, default=0)

    def compact(self, automatic: bool = False) -> Generator[AgentEvent, None, None]:
        if len(self.messages) < 2:
            yield Compacted(
                self.context_tokens,
                self.context_tokens,
                error="there's nothing to compact yet",
            )
            return
        before = self.context_tokens
        yield CompactionStarted(automatic)
        completed: Completed | None = None
        try:
            events = self.provider.stream(
                system=self.system_prompt,
                messages=[*self.messages, Message.user(COMPACT_PROMPT)],
                tools=self.tools.specs(),
                max_tokens=self.max_tokens,
            )
            with closing(events):
                for event in events:
                    if isinstance(event, Completed):
                        completed = event
            if completed is None:
                raise RuntimeError("the provider's stream ended early")
            self.usage += completed.usage
            summary = completed.message.text.strip()
            if completed.message.tool_uses or not summary:
                raise RuntimeError("the model didn't write a summary")
            if completed.stop_reason == "max_tokens":
                raise RuntimeError("the summary was cut off by the max_tokens limit")
        except Exception as e:  # noqa: BLE001 - compaction fails safe (D47)
            if completed is not None and self.journal is not None:
                self.journal.spent(completed.usage, before)
            spent = completed.usage if completed is not None else Usage()
            yield Compacted(
                before, before, error=str(e) or type(e).__name__, usage=spent
            )
            return

        self.messages[:] = [Message.user(COMPACTED_NOTE), Message.assistant(summary)]
        if self.journal is not None:
            self.journal.replace(self.messages)
        self.context_tokens = completed.usage.output_tokens
        if self.journal is not None:
            self.journal.spent(completed.usage, self.context_tokens)
        yield Compacted(before, self.context_tokens, usage=completed.usage)

    def restore(
        self,
        messages: list[Message],
        usage: Usage | None = None,
        context_tokens: int | None = None,
    ) -> None:
        previous = list(self.messages)
        self.messages[:] = messages
        if self.messages:
            self._tie_off(RESUMED_NOTE, finished={}, not_run=NEVER_RECORDED)
        problems = history_problems(self.messages)
        if problems:
            self.messages[:] = previous
            raise ValueError(
                "the saved conversation is not usable: " + "; ".join(problems)
            )
        self.usage = usage if usage is not None else Usage()
        if context_tokens is None:
            context_tokens = sum(_characters(message) for message in self.messages) // 4
        self.context_tokens = context_tokens
        if self._build_system_prompt is not None:
            self.system_prompt = self._build_system_prompt()

    def set_model(self, model: str) -> None:
        self.provider.model = model
        self.provider.effort = None
        if self.journal is not None:
            self.journal.model_changed(self.provider.name, model, None)

    def set_provider(self, provider: Provider) -> None:
        self._models_used[self.provider.name] = self.provider.model
        self.provider = provider
        if self.journal is not None:
            self.journal.model_changed(provider.name, provider.model, provider.effort)

    def model_last_used_with(self, provider_name: str) -> str | None:
        return self._models_used.get(provider_name)

    def set_effort(self, effort: str | None) -> None:
        self.provider.effort = effort
        if self.journal is not None:
            self.journal.model_changed(self.provider.name, self.provider.model, effort)

    def reset(self) -> None:
        self.messages.clear()
        self.context_tokens = 0
        self.usage = Usage()
        if self.journal is not None:
            self.journal.reset()
        if self._build_system_prompt is not None:
            self.system_prompt = self._build_system_prompt()


def _characters(message: Message) -> int:
    total = 0
    for block in message.content:
        if isinstance(block, TextBlock):
            total += len(block.text)
        elif isinstance(block, ToolResultBlock):
            total += len(block.content)
        elif isinstance(block, ToolUseBlock):
            total += len(str(block.input))
    return total
