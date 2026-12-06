"""The full-screen front end, built on Textual.

What you see when you run `wren`: the conversation scrolling in the middle,
a box to type in at the bottom, and permission questions appearing in the
conversation where they come up.

This file does the same job as repl.py: turn the agent's events into
something on screen, and answer its permission questions. The agent is
unchanged. What's different is the kind of program this is.

  * The REPL is a straight line. It calls input(), then runs the turn, and
    while the turn runs nothing else can happen.

  * A Textual app is a loop that must never stop. It redraws the screen,
    notices keys and mouse, and runs small pieces of our code ("handlers")
    in between. Each handler has to finish quickly, or the whole screen
    freezes: no spinner, no scrolling, no Escape.

But the agent is slow, on purpose: it waits on the network and on commands.
So a turn runs on a second thread (a "worker"), and the two threads follow
one rule: ONLY THE APP'S OWN THREAD TOUCHES THE SCREEN. The worker never
changes a widget. It asks the app to, with `call_from_thread`, and waits.

    worker thread                         app thread (the event loop)
    -------------                         ---------------------------
    for event in agent.run_turn(text):
        call_from_thread(show_event)  ->  mount / update widgets
    ...
    ask_permission(request)           ->  show the question
        (sleeps until answered)       <-  you press y / a / n
"""

from __future__ import annotations

import concurrent.futures
import threading
from contextlib import closing
from importlib.resources import files
from pathlib import Path
from typing import Any, ClassVar

from rich.text import Text
from textual import events, on, work
from textual.app import App, ComposeResult
from textual.binding import Binding, BindingType
from textual.containers import Vertical, VerticalScroll
from textual.css.query import NoMatches
from textual.geometry import Size
from textual.message import Message as TextualMessage
from textual.widget import Widget
from textual.widgets import Markdown, OptionList, Static, TextArea

from wren.agent import (
    Agent,
    Compacted,
    CompactionStarted,
    ToolFinished,
    ToolStarted,
    TurnFinished,
)
from wren.commands import (
    compaction_note,
    default_effort,
    effort_list,
    model_list,
    plain_call,
    provider_choices,
    remember_effort,
    remember_model,
    resume_session,
    run_command,
    session_label,
    shorten,
    switch_effort,
    switch_model,
    switch_provider,
)
from wren.exchange import ExchangeRate
from wren.footer import FOOTER_ROWS, AppState, GitState, footer_rows, git_state
from wren.memory import Memory
from wren.messages import Completed, Message, TextDelta, ToolUseBlock
from wren.prompts import COMPACTED_NOTE
from wren.sessions import SessionError, SessionStore
from wren.settings import UserDefaults
from wren.stats import RunStats
from wren.tools import Decision, PermissionRequest, ToolResult
from wren.tools.files import diff

TERMINAL_LOGO = (
    files("wren").joinpath("wren-terminal.txt").read_text(encoding="utf-8").rstrip("\n")
)

MAX_DIFF_LINES = 40
OUTPUT_TAIL_LINES = 10

KEYS_HELP = """\
Commands open in a panel above the prompt. Escape closes it.
Enter sends your message; Ctrl+J starts a new line in it.
Wren asks before edits and commands outside the sandbox: y, n, or a for "always".
/auto stops most of the questions: see /permissions for what still asks.
Escape stops Wren while it's working. Whatever it had already done stays done,
and stays in the conversation. Ctrl+Q quits.
Select text with the mouse and press Ctrl+C to copy it."""

GIT_EVERY = 100
LOGO_MIN_HEIGHT = 30
LOGO_MIN_WIDTH = 20


class Prompt(TextArea):
    class Submitted(TextualMessage):
        def __init__(self, text: str) -> None:
            super().__init__()
            self.text = text

    async def _on_key(self, event: events.Key) -> None:
        if event.key == "enter":
            event.prevent_default()
            event.stop()
            text = self.text.strip()
            if text:
                self.post_message(self.Submitted(text))
        elif event.key == "ctrl+j":
            event.prevent_default()
            event.stop()
            self.insert("\n")
        else:
            await super()._on_key(event)


class ToolCallView(Static):
    def __init__(self, call: ToolUseBlock) -> None:
        self.headline, self.detail = plain_call(call)
        super().__init__(self._line("…", "dim"), markup=False, classes="tool")

    def _line(self, outcome: str, style: str) -> Text:
        line = Text.assemble(("▸ ", "cyan"), self.headline, "  ", (outcome, style))
        if self.detail:
            line = Text("\n").join([line, Text(self.detail, style="dim")])
        return line

    def finish(self, call: ToolUseBlock, result: ToolResult) -> None:
        if result.is_error:
            shown = self._line(f"✗ {result.summary}", "red")
        else:
            shown = self._line(f"→ {result.summary}", "dim")
            if result.change is not None:
                shown = Text("\n").join(
                    [
                        shown,
                        change_text(
                            result.change, Path(call.input.get("path", "")).name
                        ),
                    ]
                )
            elif call.name == "shell":
                shown = Text("\n").join(
                    [shown, Text(_tail(result.content, OUTPUT_TAIL_LINES), style="dim")]
                )
        self.update(shown)


class PermissionPrompt(Widget, can_focus=True):
    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("y", "answer('allow')", "Yes"),
        Binding("a", "answer('always')", "Always"),
        Binding("n", "answer('deny')", "No"),
    ]

    def __init__(
        self, request: PermissionRequest, answer: concurrent.futures.Future
    ) -> None:
        super().__init__(classes="permission")
        self.request = request
        self.answer = answer

    def compose(self) -> ComposeResult:
        request = self.request
        yield Static(Text(request.title, style="bold yellow"), markup=False)
        if request.explanation:
            yield Static(
                Text.assemble(("Wren says: ", "bold"), request.explanation),
                markup=False,
            )
            yield Static(
                Text(
                    "That is Wren's description. What will actually run is:",
                    style="dim",
                ),
                markup=False,
            )
        if request.change is not None:
            yield Static(
                change_text(request.change, request.change.path.name),
                markup=False,
                classes="detail",
            )
        else:
            command = request.explanation != ""
            yield Static(
                Text(("$ " if command else "") + request.detail),
                markup=False,
                classes="detail",
            )
        choices = Text.assemble(("y", "bold"), " yes   ")
        if request.scope is not None:
            choices.append_text(
                Text.assemble(
                    ("a", "bold"),
                    f" always allow {request.scope_label} this session   ",
                )
            )
        choices.append_text(
            Text.assemble(("n", "bold"), " no   ", ("esc", "bold"), " stop")
        )
        yield Static(choices, markup=False)

    def action_answer(self, choice: str) -> None:
        if choice == "always" and self.request.scope is None:
            return
        if not self.answer.done():
            self.answer.set_result(Decision(choice))
        self.app.query_one("#prompt").focus()
        self.remove()


class Picker(OptionList):
    BINDINGS: ClassVar[list[BindingType]] = [
        Binding(
            "space", "select_for_session", "Choose for this session only", show=False
        )
    ]

    def __init__(
        self, rows: list[tuple[str, Any]], on_choice, saves: bool = False
    ) -> None:
        super().__init__(*[Text(label) for label, _ in rows], classes="picker")
        self.values = [value for _, value in rows]
        self.on_choice = on_choice
        self.saves = saves
        self.session_only = False

    def action_select(self) -> None:
        self.session_only = False
        super().action_select()

    def action_select_for_session(self) -> None:
        self.session_only = True
        super().action_select()


class CommandPanel(VerticalScroll):
    def __init__(self) -> None:
        super().__init__(id="panel")
        self.border_subtitle = "esc to go back"

    @property
    def is_open(self) -> bool:
        return self.has_class("open")

    async def show(self, title: str, content: Widget, keys: str = "↑↓ scroll") -> None:
        await self.remove_children()
        await self.mount(content)
        self.border_title = title
        self.border_subtitle = f"{keys} · esc to go back"
        self.add_class("open")
        self.scroll_home(animate=False)
        (content if content.can_focus else self).focus()

    async def hide(self) -> None:
        self.remove_class("open")
        await self.remove_children()


class FooterRows(Static):
    DEFAULT_CSS = f"""
    FooterRows {{
        dock: bottom;
        height: {FOOTER_ROWS};
        padding: 0 1;
        background: $surface;
        color: $text;
        text-wrap: nowrap;
    }}
    """

    def __init__(self, rows) -> None:
        super().__init__("", id="footer", markup=False)
        self.rows = rows

    def redraw(self) -> None:
        width = self.content_size.width or 80
        self.update(Text("\n").join(self.rows(width)))

    def on_resize(self) -> None:
        self.redraw()


class WrenApp(App):
    TITLE = "wren"

    CSS = """
    #logo { dock: top; height: auto; padding: 0 1; color: $accent; text-wrap: nowrap; }
    #body { height: 1fr; }
    #chat { height: 1fr; }
    #transcript { height: 1fr; padding: 0 1; }
    #prompt { height: auto; max-height: 10; border: round $accent; }
    /* Three voices, told apart by the bar down the left edge:
         you          accent bar, tinted band, bold
         the model    green bar
         the harness  grey bar, muted text (tool calls, notes)
       so a glance down the left margin shows who said what. */
    .user { margin: 2 0 0 0; padding: 0 1; border-left: outer $accent; background: $accent 12%; color: $text; text-style: bold; }
    .assistant { margin: 1 0 0 0; padding: 0 0 0 1; border-left: outer $success; background: transparent; }
    .assistant > *:last-child { margin-bottom: 0; }
    .tool { margin: 0; padding: 0 0 0 1; border-left: outer $surface-lighten-3; }
    .note { margin: 1 0 0 0; padding: 0 0 0 1; border-left: outer $surface-lighten-3; color: $text-muted; }
    .error { margin: 1 0 0 0; padding: 0 0 0 1; border-left: outer $error; color: $error; }
    .output { margin: 1 0 0 0; padding: 0 0 0 1; border-left: outer $surface-lighten-3; }
    .permission { height: auto; margin: 1 0 0 2; padding: 0 1; border: round $warning; }
    .permission:focus { border: heavy $warning; }
    .permission .detail { margin: 0 0 1 0; }
    #panel { display: none; height: auto; max-height: 60%; padding: 0 1; border: round $accent; }
    #panel.open { display: block; }
    #panel:focus-within { border: heavy $accent; }
    .picker { height: auto; border: none; padding: 0; background: transparent; }
    """

    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("escape", "stop", "Stop Wren", priority=True),
        Binding("ctrl+d", "quit", "Quit"),
    ]

    def __init__(
        self,
        agent: Agent,
        memory: Memory | None = None,
        sessions: SessionStore | None = None,
        notice: str = "",
        choose_session: bool = False,
        defaults: UserDefaults | None = None,
        exchange: ExchangeRate | None = None,
    ) -> None:
        super().__init__()
        self.agent = agent
        self.exchange = exchange
        self.memory = memory
        self.sessions = sessions
        self.defaults = defaults
        self.notice = notice
        self.choose_session = choose_session
        self.busy = False
        self._stop = threading.Event()
        self._reply: Markdown | None = None
        self._stream: Any = None
        self._tool_views: dict[str, ToolCallView] = {}
        self._question: PermissionPrompt | None = None
        self._frame = 0

        self.stats = RunStats()
        self.git: GitState | None = None
        self._windows_asked: set[tuple[str, str]] = set()
        self.resumed = sessions is not None and sessions.current_id is not None

        agent.tools.permissions.ask = self.ask_permission
        agent.tools.context.should_stop = self._stop.is_set

    def compose(self) -> ComposeResult:
        yield Static(self._logo_text(), id="logo", markup=False)
        yield FooterRows(self._footer_rows)
        with Vertical(id="body"):
            with Vertical(id="chat"):
                yield VerticalScroll(id="transcript")
                yield CommandPanel()
            yield Prompt(
                id="prompt",
                placeholder="Ask Wren something, or /help",
                show_line_numbers=False,
            )

    def _footer_rows(self, width: int) -> list[Text]:
        state = AppState(
            busy=self.busy,
            stopping=self._stop.is_set(),
            frame=self._frame,
            git=self.git,
            steering_files=len(self.memory.steering_files) if self.memory else None,
            memory_files=len(self.memory.files) if self.memory else None,
            session_id=self.sessions.current_id if self.sessions else None,
            resumed=self.resumed,
            gbp_per_usd=self.exchange.gbp_per_usd if self.exchange else None,
        )
        return footer_rows(self.agent, self.stats, state, width)

    async def on_mount(self) -> None:
        self.transcript.anchor()
        self.set_interval(0.1, self._tick)
        self._show_status()
        self.refresh_git()
        self._maybe_look_up_rate()
        self._maybe_look_up_window()
        self.prompt.focus()
        await self._draw_conversation()

    def on_unmount(self) -> None:
        self._stop.set()

    def _logo_text(self, size: Size | None = None) -> str:
        size = self.size if size is None else size
        if size.width < LOGO_MIN_WIDTH or size.height < LOGO_MIN_HEIGHT:
            return "wren"
        return TERMINAL_LOGO

    def on_resize(self, event: events.Resize) -> None:
        for logo in self.query(Static).filter("#logo"):
            logo.update(self._logo_text(event.size))

    async def _draw_conversation(self) -> None:
        await self.transcript.remove_children()
        await self._announce_memory()
        if self.notice:
            await self.note(self.notice)
            self.notice = ""
        pending: dict[str, ToolCallView] = {}
        for message in self.agent.messages:
            await self._draw_message(message, pending)
        self._show_status()
        self.to_the_end()
        if self.choose_session:
            self.choose_session = False
            await self.pick_session()

    async def _draw_message(
        self, message: Message, pending: dict[str, ToolCallView]
    ) -> None:
        if message.role == "user":
            for result in message.tool_results:
                view = pending.pop(result.tool_use_id, None)
                if view is not None:
                    first_line = shorten(
                        (result.content.strip().splitlines() or [""])[0], 70
                    )
                    view.update(
                        view._line(
                            ("✗ " if result.is_error else "→ ") + first_line,
                            "red" if result.is_error else "dim",
                        )
                    )
            if message.text == COMPACTED_NOTE:
                await self.note(message.text)
            elif message.text:
                await self.add(
                    Static(
                        Text.assemble(("› ", "bold"), message.text),
                        markup=False,
                        classes="user",
                    )
                )
        else:
            if message.text:
                await self.add(Markdown(message.text, classes="assistant"))
            for call in message.tool_uses:
                pending[call.id] = ToolCallView(call)
                await self.add(pending[call.id])

    async def _announce_memory(self) -> None:
        if self.memory:
            for announcement in self.memory.announcements():
                await self.note(announcement)

    @property
    def transcript(self) -> VerticalScroll:
        return self.query_one("#transcript", VerticalScroll)

    @property
    def panel(self) -> CommandPanel:
        return self.query_one("#panel", CommandPanel)

    @property
    def prompt(self) -> Prompt:
        return self.query_one("#prompt", Prompt)

    async def add(self, widget: Widget) -> Widget:
        await self.transcript.mount(widget)
        return widget

    async def ask(self, widget: Widget) -> None:
        await self.transcript.mount(widget)
        # D161: focusing with a scroll jumps to the top before layout, so re-anchor instead.
        widget.focus(scroll_visible=False)
        self.to_the_end()

    def to_the_end(self) -> None:
        self.transcript.anchor()
        self.call_after_refresh(self.transcript.scroll_end, animate=False)

    async def note(self, text: str, classes: str = "note") -> None:
        await self.add(Static(text, markup=False, classes=classes))

    @on(Prompt.Submitted)
    async def submitted(self, message: Prompt.Submitted) -> None:
        text = message.text
        if text.startswith("/"):
            self.prompt.clear()
            await self.run_slash(text)
        elif self.busy:
            self.notify("Wren is still working. Press Escape to stop it first.")
        else:
            self.prompt.clear()
            await self.add(
                Static(
                    Text.assemble(("› ", "bold"), text), markup=False, classes="user"
                )
            )
            self.to_the_end()
            self.busy = True
            self._stop.clear()
            self.stats.start_turn()
            self._show_status()
            self.run_turn(text)

    async def run_slash(self, line: str) -> None:
        name = line.split()[0].lower()
        if self.busy and name in (
            "/clear",
            "/compact",
            "/provider",
            "/model",
            "/effort",
            "/resume",
        ):
            self.notify(
                "Wren is still working. Press Escape to stop it, or try that when it has finished."
            )
            return
        await self.close_panel()
        result = run_command(
            self.agent, line, KEYS_HELP, self.memory, self.sessions, self.defaults
        )

        if result.quit:
            self.action_quit_wren()
        elif result.pick_provider:
            await self.pick_provider()
        elif result.pick_model:
            self.busy = True
            self._show_status()
            self.fetch_models()
        elif result.pick_effort:
            self.busy = True
            self._show_status()
            self.fetch_efforts()
        elif result.pick_session:
            await self.pick_session()
        elif result.resumed:
            self.notice = result.text
            self.resumed = True
            await self._draw_conversation()
        elif result.compact:
            self.busy = True
            self._stop.clear()
            self._show_status()
            self.run_compact()
        elif result.panel and not result.is_error:
            await self.panel.show(line, Static(result.text, markup=False))
        else:
            if result.cleared:
                self.resumed = False
                await self._draw_conversation()
            if result.text:
                await self.note(result.text, "error" if result.is_error else "output")
        self._show_status()

    async def close_panel(self) -> None:
        if self.panel.is_open:
            await self.panel.hide()
            self.prompt.focus()

    @work(thread=True, exclusive=True, group="turn")
    def run_turn(self, text: str) -> None:
        error: Exception | None = None
        try:
            with closing(self.agent.run_turn(text)) as turn:
                for event in turn:
                    if self._stop.is_set():
                        break
                    self._on_app_thread(self.show_event, event)
        except Exception as e:  # noqa: BLE001 - network trouble, a bad API key...
            error = e
        self._on_app_thread(self.turn_ended, error)

    @work(thread=True, exclusive=True, group="turn")
    def run_compact(self) -> None:
        error: Exception | None = None
        try:
            with closing(self.agent.compact()) as events:
                for event in events:
                    if self._stop.is_set():
                        break
                    self._on_app_thread(self.show_event, event)
        except Exception as e:  # noqa: BLE001 - shown to you, as for a turn
            error = e
        self._on_app_thread(self.turn_ended, error)

    async def pick_provider(self) -> None:
        await self._open_picker(
            "/provider",
            provider_choices(self.agent, self.defaults),
            self._provider_chosen,
        )

    async def _provider_chosen(self, name: str) -> None:
        text, ok = switch_provider(self.agent, name, user=self.defaults)
        await self.note(text, "output" if ok else "error")
        self._show_status()

    @work(thread=True, exclusive=True, group="turn")
    def fetch_models(self) -> None:
        models, problem = model_list(self.agent)
        self._on_app_thread(self.pick_model, models, problem)

    async def pick_model(self, models: list[str], problem: str) -> None:
        self.busy = False
        self._show_status()
        if problem:
            await self.note(problem, "error")
            return
        current = self.agent.provider.model
        rows = [
            (model + ("   (in use)" if model == current else ""), model)
            for model in models
        ]
        await self._open_picker(
            f"/model · {self.agent.provider.name}", rows, self._model_chosen, saves=True
        )

    async def _model_chosen(self, model: str, remember: bool) -> None:
        text = switch_model(self.agent, model)
        if remember:
            text = f"{text} {remember_model(self.agent, self.defaults)}".strip()
        await self.note(text)
        self._show_status()

    @work(thread=True, exclusive=True, group="turn")
    def fetch_efforts(self) -> None:
        levels, problem = effort_list(self.agent)
        self._on_app_thread(self.pick_effort, levels, problem)

    async def pick_effort(self, levels: list[str], problem: str) -> None:
        self.busy = False
        self._show_status()
        if problem:
            await self.note(problem)
            return
        current = self.agent.provider.effort
        usual = default_effort(self.agent)
        means = f": {usual} for this model" if usual else ": let the model decide"
        rows = [(f"default{means}" + ("   (in use)" if current is None else ""), None)]
        rows += [
            (level + ("   (in use)" if level == current else ""), level)
            for level in levels
        ]
        await self._open_picker(
            f"/effort · {self.agent.provider.model}",
            rows,
            self._effort_chosen,
            saves=True,
        )

    async def _effort_chosen(self, effort: str | None, remember: bool) -> None:
        text = switch_effort(self.agent, effort)
        if remember:
            text = f"{text} {remember_effort(self.agent, self.defaults)}".strip()
        await self.note(text)
        self._show_status()

    async def pick_session(self) -> None:
        saved = (
            [s for s in self.sessions.saved() if s.id != self.sessions.current_id]
            if self.sessions
            else []
        )
        if not saved:
            await self.note("There are no other saved conversations for this folder.")
            return
        rows = [(session_label(session), session) for session in saved[:50]]
        await self._open_picker("/resume", rows, self._session_chosen)

    async def _session_chosen(self, session) -> None:
        if self.sessions is None:
            await self.note("Session saving is not available.")
            return
        try:
            self.notice = resume_session(self.agent, self.sessions, session)
        except (SessionError, ValueError) as e:
            await self.note(f"couldn't resume: {e}", "error")
            return
        self.resumed = True
        await self._draw_conversation()

    async def _open_picker(
        self, title: str, rows: list, on_choice, saves: bool = False
    ) -> None:
        keys = (
            "↑↓ move · enter set as default · space this session only"
            if saves
            else "↑↓ move · enter choose"
        )
        await self.panel.show(title, Picker(rows, on_choice, saves), keys=keys)

    @on(OptionList.OptionSelected)
    async def _picked(self, event: OptionList.OptionSelected) -> None:
        picker = event.option_list
        if isinstance(picker, Picker):
            value, on_choice = picker.values[event.option_index], picker.on_choice
            session_only = picker.session_only
            await self.close_panel()
            if picker.saves:
                await on_choice(value, not session_only)
            else:
                await on_choice(value)

    def _on_app_thread(self, method, *args) -> None:
        try:
            self.call_from_thread(method, *args)
        except RuntimeError:
            self._stop.set()

    def ask_permission(self, request: PermissionRequest) -> Decision:
        answer: concurrent.futures.Future = concurrent.futures.Future()
        self._on_app_thread(self.show_question, request, answer)
        while True:
            try:
                return answer.result(timeout=0.1)
            except concurrent.futures.TimeoutError:
                if self._stop.is_set():
                    self._on_app_thread(self.hide_question)
                    return Decision.DENY

    async def show_event(self, event: Any) -> None:
        self.stats.record(event, self.agent.provider)

        if isinstance(event, TextDelta):
            if self._reply is None:
                self._reply = Markdown("", classes="assistant")
                await self.add(self._reply)
                self._stream = Markdown.get_stream(self._reply)
            await self._stream.write(event.text)

        elif isinstance(event, Completed):
            await self._end_reply()
            if event.stop_reason == "max_tokens":
                await self.note("[reply cut off: hit the max_tokens limit]", "error")

        elif isinstance(event, ToolStarted):
            await self._end_reply()
            view = ToolCallView(event.call)
            self._tool_views[event.call.id] = view
            await self.add(view)

        elif isinstance(event, ToolFinished):
            view = self._tool_views.pop(event.call.id, None)
            if view is not None:
                view.finish(event.call, event.result)

        elif isinstance(event, CompactionStarted):
            why = "it passed the context budget" if event.automatic else "as you asked"
            await self.note(f"[compacting the conversation, {why}…]")

        elif isinstance(event, Compacted):
            await self.note(compaction_note(event), "error" if event.error else "note")

        elif isinstance(event, TurnFinished):
            if event.hit_step_limit:
                await self.note(
                    f"[stopped after {event.steps} model calls, the limit for one turn: say 'continue' to carry on]",
                    "error",
                )

    async def _end_reply(self) -> None:
        if self._stream is not None:
            await self._stream.stop()
        self._reply = self._stream = None

    async def show_question(
        self, request: PermissionRequest, answer: concurrent.futures.Future
    ) -> None:
        await self.close_panel()
        self._question = PermissionPrompt(request, answer)
        await self.ask(self._question)

    def hide_question(self) -> None:
        if self._question is not None and self._question.is_attached:
            self._question.remove()
        self._question = None

    async def turn_ended(self, error: Exception | None) -> None:
        await self._end_reply()
        self.hide_question()
        for view in self._tool_views.values():
            view.update(view._line("✗ stopped", "red"))
        self._tool_views.clear()
        if error is not None:
            await self.note(f"error: {error}", "error")
            await self.note(
                "The turn stopped there. What happened before the error is kept in the conversation."
            )
        elif self._stop.is_set():
            await self.note(
                "[stopped: anything Wren had already done is kept, and it knows where it stopped]"
            )
        self.busy = False
        self.stats.end_turn()
        self._show_status()
        self.refresh_git()
        self.prompt.focus()

    async def action_stop(self) -> None:
        if self.panel.is_open:
            await self.close_panel()
        elif self.busy and not self._stop.is_set():
            self._stop.set()
            self._show_status()

    def action_quit_wren(self) -> None:
        self._stop.set()
        self.exit()

    async def action_quit(self) -> None:
        self.action_quit_wren()

    def _tick(self) -> None:
        self._frame += 1
        if self.busy or self._frame % 10 == 0:
            self._show_status()
        if not self.busy and self._frame % 10 == 0:
            self._maybe_look_up_window()
        if not self.busy and self._frame % GIT_EVERY == 0:
            self.refresh_git()
            self._maybe_look_up_rate()

    def _show_status(self) -> None:
        try:
            footer = self.query_one("#footer", FooterRows)
        except NoMatches:
            return
        footer.redraw()

    @work(thread=True, exclusive=True, group="git")
    def refresh_git(self) -> None:
        found = git_state(self.agent.tools.context.root)
        try:
            self.call_from_thread(self._git_found, found)
        except RuntimeError:
            pass

    def _git_found(self, found: GitState | None) -> None:
        self.git = found
        self._show_status()

    def _maybe_look_up_rate(self) -> None:
        if self.exchange and self.exchange.claim_lookup():
            self.look_up_rate()

    @work(thread=True, exclusive=True, group="rate")
    def look_up_rate(self) -> None:
        assert self.exchange is not None  # noqa: S101 - only started when there is one
        self.exchange.look_up()

    def _maybe_look_up_window(self) -> None:
        model = (self.agent.provider.name, self.agent.provider.model)
        if not self.agent.context_window_checked and model not in self._windows_asked:
            self._windows_asked.add(model)
            self.look_up_window()

    @work(thread=True, exclusive=True, group="window")
    def look_up_window(self) -> None:
        self.agent.look_up_context_window()


def change_text(change, name: str) -> Text:
    if change.before is None:
        lines = change.after.splitlines()
        colour = "green"
        shown = [("+ " + line, colour) for line in lines[:MAX_DIFF_LINES]]
    else:
        lines = diff(change.before, change.after, name).splitlines()[2:]
        shown = [(line, _diff_style(line)) for line in lines[:MAX_DIFF_LINES]]
    text = Text("\n").join(Text(line, style=style) for line, style in shown)
    if len(lines) > MAX_DIFF_LINES:
        text.append(f"\n… and {len(lines) - MAX_DIFF_LINES:,} more lines", style="dim")
    return text


def _diff_style(line: str) -> str:
    if line.startswith("+"):
        return "green"
    if line.startswith("-"):
        return "red"
    return "cyan" if line.startswith("@@") else ""


def _tail(text: str, count: int) -> str:
    lines = text.splitlines()
    if len(lines) <= count:
        return "\n".join(lines)
    return "\n".join([f"… {len(lines) - count:,} earlier lines", *lines[-count:]])
