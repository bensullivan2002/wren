"""Slash commands, and the bits of text every front end shows the same way.

Wren has two front ends: the full-screen app (tui.py) and the plain REPL
(repl.py). `/tools` should say the same thing in both, so the commands live
here and return plain text. Each front end decides how to display it, and
what to do when a command asks to quit or clears the conversation.

Nothing here prints or reads input. That's the same rule the agent follows,
for the same reason: it's what lets more than one interface exist.
"""

from __future__ import annotations

import json
import os
import textwrap
from dataclasses import dataclass
from datetime import datetime

from wren import mcp_config
from wren.agent import Agent, Compacted
from wren.config import API_KEYS, CHATGPT, COMPACTION_MARGIN, default_choice
from wren.memory import Memory
from wren.messages import (
    Message,
    ReasoningBlock,
    TextBlock,
    ToolResultBlock,
    ToolUseBlock,
)
from wren.providers import PROVIDERS, make_provider
from wren.sessions import SavedSession, SessionError, SessionStore
from wren.settings import UserDefaults
from wren.tools import ToolError
from wren.tools.sandbox import PROTECTED
from wren.tools.sandbox import available as sandbox_available

COMMANDS = """\
/help          show this list
/tools         list the tools Wren can use
/tools NAME    show exactly what the model is told about one tool
/mcp           show the MCP servers from ~/.wren/mcp.json, and their tools
/history       show the conversation exactly as Wren holds it
/system        show the system prompt sent with every request
/usage         tokens used in this conversation, and how full the context is
/compact       replace the conversation with a summary of it, to save tokens
/provider      choose a different provider: anthropic, openai (/provider NAME)
/model         choose a different model (/model NAME switches straight to it)
/effort        choose how hard the model works on each reply (/effort LEVEL)
/resume        go back to an earlier conversation in this folder (/resume ID)
/permissions   show what you've said Wren may always do this session
/auto          switch auto mode on or off: no questions for edits to the project's files
/memory        show loaded steering (WREN.md, AGENTS.md) and memory (MEMORY.md)
/remember X    add the note X to MEMORY.md in the working directory
/clear         start a fresh conversation (the old one stays saved)
/quit          exit"""


@dataclass
class CommandResult:
    text: str = ""  # what to show
    is_error: bool = False
    quit: bool = False  # the front end should exit
    compact: bool = False  # the front end should run agent.compact() (a model call, so it takes a while)
    # Shown for reference, not part of the conversation: a front end with
    # somewhere better than the transcript to put it should use that.
    panel: bool = False
    pick_provider: bool = (
        False  # the front end should offer the providers to choose from
    )
    pick_model: bool = False  # ...or the provider's models
    pick_effort: bool = False  # ...or the effort levels the current model takes
    pick_session: bool = False  # ...or this folder's saved sessions
    resumed: bool = False  # the conversation was swapped for a saved one; redraw it
    cleared: bool = False  # the conversation was reset; a front end with a transcript should empty it


def run_command(
    agent: Agent,
    line: str,
    keys_help: str = "",
    memory: Memory | None = None,
    sessions: SessionStore | None = None,
    defaults: UserDefaults | None = None,
) -> CommandResult:
    """Run one slash command. `keys_help` is the front end's own note about
    its keys (Ctrl-C, Escape...), added to the end of /help. `defaults` is
    where the user's saved defaults are read from (never written here: only
    a picker's Enter saves one)."""
    name, *args = line.split()
    name = name.lower()

    if name == "/provider":
        if not args:
            return CommandResult(pick_provider=True)
        text, ok = switch_provider(agent, args[0].lower(), user=defaults)
        return CommandResult(text, is_error=not ok)
    if name == "/model":
        if not args:
            return CommandResult(pick_model=True)
        return CommandResult(switch_model(agent, args[0]))
    if name == "/effort":
        if not args:
            return CommandResult(pick_effort=True)
        return CommandResult(
            switch_effort(
                agent, None if args[0].lower() == "default" else args[0].lower()
            )
        )
    if name == "/resume":
        if sessions is None:
            return CommandResult("Sessions aren't being saved.", is_error=True)
        if not args:
            return CommandResult(pick_session=True)
        try:
            return CommandResult(
                resume_session(agent, sessions, sessions.find(args[0])), resumed=True
            )
        except (SessionError, ValueError) as e:
            return CommandResult(f"couldn't resume: {e}", is_error=True)

    if name == "/memory":
        return CommandResult(
            memory.describe()
            if memory
            else "Steering and memory files are switched off.",
            panel=True,
        )
    if name == "/remember":
        return _remember(memory, line.partition(" ")[2].strip())

    if name in ("/quit", "/exit"):
        return CommandResult(quit=True)
    if name == "/help":
        return CommandResult(f"{COMMANDS}\n\n{keys_help}".rstrip(), panel=True)
    if name == "/clear":
        agent.reset()
        return CommandResult("Conversation cleared.", cleared=True)
    if name == "/compact":
        return CommandResult(compact=True)
    if name == "/usage":
        return CommandResult(_usage(agent), panel=True)
    if name == "/system":
        return CommandResult(agent.system_prompt, panel=True)
    if name == "/history":
        return CommandResult(_history(agent), panel=True)
    if name == "/permissions":
        return CommandResult(_permissions(agent), panel=True)
    if name == "/auto":
        return CommandResult(_auto(agent))
    if name == "/tools":
        return _tools(agent, args[0] if args else None)
    if name == "/mcp":
        return CommandResult(_mcp(agent), panel=True)
    return CommandResult(f"unknown command {name}  (try /help)", is_error=True)


def _tools(agent: Agent, name: str | None) -> CommandResult:
    if name is None:
        lines = []
        for tool in agent.tools:
            first_sentence = tool.description.split(". ")[0].rstrip(".")
            lines.append(f"{tool.name:<12} {first_sentence}")
        lines.append("\n/tools NAME shows exactly what the model is told about a tool.")
        return CommandResult("\n".join(lines), panel=True)
    tool = agent.tools.get(name)
    if tool is None:
        return CommandResult(f"no tool named {name}", is_error=True)
    spec = tool.spec()
    return CommandResult(
        json.dumps(
            {
                "name": spec.name,
                "description": spec.description,
                "input_schema": spec.input_schema,
            },
            indent=2,
        ),
        panel=True,
    )


_MCP_EXAMPLE = """\
{
  "mcpServers": {
    "NAME": {"command": "PROGRAM", "args": ["..."], "env": {"TOKEN": "${TOKEN}"}}
  }
}"""


def _mcp(agent: Agent) -> str:
    """The MCP servers: what was configured, what started, and what each
    offers. Every line says where its facts come from (D146): the config
    file, the server's own report, or what Wren did."""
    servers = agent.tools.mcp
    path = mcp_config.default_path()
    if servers is None:
        return (
            f"No MCP servers are configured. To add one, write {path}:\n\n{_MCP_EXAMPLE}\n\n"
            "Servers start when Wren starts, so restart Wren after changing it."
        )
    lines = [
        f"MCP servers, from {servers.config.path or path} (read when Wren started)",
        "",
    ]
    for status in servers.statuses:
        lines.append(f"{status.name}")
        lines.append(f"  command:  {status.command}")
        if status.running:
            tools = [
                tool
                for tool in agent.tools
                if getattr(tool, "server", None) == status.name
            ]
            lines.append(
                f"  state:    running, {len(tools)} tool{'s' if len(tools) != 1 else ''} offered to the model"
            )
            lines.append(
                f"  protocol: {status.protocol_version} (agreed with the server when it started)"
            )
            if status.server_info is not None:
                version = (
                    f" {status.server_info.version}"
                    if status.server_info.version
                    else ""
                )
                lines.append(
                    f"  server:   {status.server_info.name}{version} (as the server describes itself)"
                )
            for tool in tools:
                lines.append(f"    {tool.name}")
        else:
            lines.append(f"  state:    not running: {status.error}")
        lines.append(f"  log:      {status.log}")
        lines.append("")
    if servers.config.problems:
        lines.append("Skipped:")
        lines.extend(f"  {problem}" for problem in servers.config.problems)
        lines.append("")
    lines.append(
        'Every MCP tool call asks first; "always" covers one tool for this session.\n'
        "/tools NAME shows exactly what the model is told about a tool."
    )
    return "\n".join(lines)


# --- Models and sessions: used by the commands above, and by the pickers ------


def missing_key(provider_name: str) -> str | None:
    """The environment variable a provider needs and doesn't have, if any."""
    key = API_KEYS.get(provider_name)
    return key[0] if key is not None and not os.environ.get(key[0]) else None


def on_plan(agent: Agent, provider_name: str) -> bool:
    """Whether this run pays for that provider with a ChatGPT plan, not a key."""
    return provider_name == "openai" and agent.auth == CHATGPT


def still_needed(agent: Agent, provider_name: str) -> str | None:
    """What a provider still needs before this run can use it, in a few
    words, or None if nothing."""
    if on_plan(agent, provider_name):
        from wren.auth.chatgpt import ChatGPTAuthError, ChatGPTSession

        try:
            ChatGPTSession().check()  # reads the saved sign-in; sends nothing
        except ChatGPTAuthError:
            return "`wren login`, for ChatGPT plan usage"
        return None
    variable = missing_key(provider_name)
    return f"{variable} to be set" if variable else None


def provider_choices(
    agent: Agent, user: UserDefaults | None = None
) -> list[tuple[str, str]]:
    """Each provider, with a note on where it stands: (label, name)."""
    rows = []
    for name in PROVIDERS:
        needs = still_needed(agent, name) if name != agent.provider.name else None
        if name == agent.provider.name:
            note = f"   (in use, with {agent.provider.model})"
        elif needs:
            note = f"   (needs {needs})"
        else:
            note = f"   ({agent.model_last_used_with(name) or default_choice(name, user)[0]})"
        rows.append((name + note, name))
    return rows


def switch_provider(
    agent: Agent,
    name: str,
    model: str | None = None,
    effort: str | None = None,
    user: UserDefaults | None = None,
) -> tuple[str, bool]:
    """Move the conversation to another provider. Returns what to say, and
    whether it worked. On any failure the current provider is kept.

    With no `model` given, it goes back to the one this conversation last
    used there, or else to the provider's default. When that is the default
    model, it also gets the default effort, as it would at startup. A model
    named by the caller (resuming a session) brings its own effort."""
    if name not in PROVIDERS:
        return f"no provider called {name}. There are: {', '.join(PROVIDERS)}", False
    if name == agent.provider.name:
        return f"Already using {name}.", True
    variable = None if on_plan(agent, name) else missing_key(name)
    if variable:
        return (
            f"{name} needs an API key: set {variable} in your shell and start Wren again.",
            False,
        )
    default_model, default_level = default_choice(name, user)
    if model is None:
        model = agent.model_last_used_with(name) or default_model
        if model == default_model:
            effort = default_level
    try:
        # Built the way this run started (agent.auth), so switching away
        # and back can't change who pays.
        provider = make_provider(name, model, effort, auth=agent.auth)
    except Exception as e:  # noqa: BLE001 - the SDK refused to start, or you're not signed in
        return f"couldn't start {name}: {e}", False
    agent.set_provider(provider)
    note = f"Now using {name}, with {provider.model}."
    if on_plan(agent, name):
        note += " Paid for by your ChatGPT plan."
    if agent.messages:
        note += " Its first reply re-reads the conversation at full price, and the earlier model's private reasoning doesn't carry over."
    return note, True


def remember_model(agent: Agent, user: UserDefaults | None) -> str:
    """Save the model now in use as this provider's default, for every
    future session. Called after the model was chosen with Enter.

    What's saved is the model with the effort it now has. Choosing a new
    model puts effort back to that model's own default (set_model), so that
    is what's saved with it; choosing the model already in use leaves its
    effort alone. Starting Wren later is not choosing a model, so it takes
    the pair as saved."""
    if user is None:
        return ""
    provider = agent.provider
    try:
        user.save(provider.name, provider.model, provider.effort)
    except OSError as e:
        return f"Couldn't save {provider.model} as your default: {e}"
    return f"Saved {provider.model} as your default {provider.name} model, for every session."


def remember_effort(agent: Agent, user: UserDefaults | None) -> str:
    """Save the effort now in use as the default effort for this provider's
    default model. Called after it was chosen with Enter.

    An effort level belongs to a model, and a model chosen only for this
    session (Space) isn't the default one, so there's nothing to attach
    the level to: it stays in this session."""
    if user is None:
        return ""
    provider = agent.provider
    default_model, _ = default_choice(provider.name, user)
    if provider.model != default_model:
        return (
            f"This effort is for this session only: your default {provider.name} model is {default_model}, "
            f"and efforts are saved with it. Choose {provider.model} with Enter to make it the default."
        )
    try:
        user.save(provider.name, provider.model, provider.effort)
    except OSError as e:
        return f"Couldn't save your default effort: {e}"
    level = provider.effort or "the model's own default"
    return f"Saved {level} as your default effort with {provider.model}, for every session."


def switch_model(agent: Agent, model: str) -> str:
    if model == agent.provider.model:
        return f"Already using {model}."
    had_effort = agent.provider.effort
    agent.set_model(model)
    note = f"Now using {model}."
    if had_effort:
        note += " Effort is back to this model's default (/effort to change it)."
    if agent.messages:
        note += " Its first reply re-reads the conversation at full price: the cache is kept per model."
    return note


def switch_effort(agent: Agent, effort: str | None) -> str:
    if effort == agent.provider.effort:
        return f"Effort is already {effort_name(agent)}."
    agent.set_effort(effort)
    note = f"Effort is now {effort_name(agent)}."
    if agent.messages:
        note += " The next reply re-reads the conversation at full price: changing effort resets the cache."
    return note


def effort_name(agent: Agent, explain: bool = False) -> str:
    """The effort in use, in words. With `explain`, a default is spelled
    out: what it is for this model, and how we know."""
    provider = agent.provider
    if provider.effort:
        return provider.effort
    if not explain:
        return "the model's default"
    default = default_effort(agent)
    if default is None:
        return (
            f"the model's default (Wren doesn't know what that is for {provider.model})"
        )
    source = getattr(provider, "default_effort_source", "")
    return f"the model's default, which is {default} for {provider.model}" + (
        f"  ({source})" if source else ""
    )


def default_effort(agent: Agent) -> str | None:
    try:
        return agent.provider.default_effort()
    except Exception:  # noqa: BLE001 - no network, a bad key...: shown as unknown
        return None


def _effort_evidence(agent: Agent) -> list[str]:
    """Keep the request record, response metadata and token counts separate.

    OpenAI can return effort in the response; other providers may not.
    Missing response metadata stays unknown, even when effort was sent.
    """
    call = agent.last_call
    name = agent.provider.name
    if call is None:
        return ["Last request: (none yet)"]
    sent = (
        f"effort {call.effort_sent}"
        if call.effort_sent
        else "no effort setting, so the model's default applied"
    )
    reported = (
        f"{call.effort_reported}  (as reported by {name})"
        if call.effort_reported is not None
        else f"not reported by {name}"
    )
    return [
        f"Last request was sent with: {sent}  (Wren's record)",
        f"Effort in the last reply: {reported}",
        (
            f"Thinking in the last reply: {call.usage.thinking_tokens:,} of {call.usage.output_tokens:,} output tokens"
            f"  (as reported by {name}; more effort usually means more)"
        ),
    ]


def effort_list(agent: Agent) -> tuple[list[str], str]:
    """The effort levels the current model takes, or a note to show if it
    takes none, or they couldn't be fetched."""
    try:
        levels = agent.provider.efforts()
    except Exception as e:  # noqa: BLE001 - no network, a bad key, a model the API doesn't know...
        return (
            [],
            f"couldn't find out which effort levels {agent.provider.model} takes: {e}. You can still set one: /effort LEVEL",
        )
    if not levels:
        return [], (
            f"{agent.provider.model} has no separate effort setting. "
            "If this provider offers a choice, it's among its models: /model"
        )
    return levels, ""


def model_list(agent: Agent) -> tuple[list[str], str]:
    """The provider's models, and a problem to report if they couldn't be fetched."""
    try:
        return agent.provider.models(), ""
    except Exception as e:  # noqa: BLE001 - no network, a bad key...
        return (
            [],
            f"couldn't list the models: {e}. You can still switch by name: /model NAME",
        )


def resume_session(agent: Agent, sessions: SessionStore, session: SavedSession) -> str:
    """Swap the conversation for a saved one, and carry on writing to its file."""
    if session.id == sessions.current_id:
        raise SessionError("that's the conversation you're in")
    # Point the journal at that session's file first, so that anything
    # `restore` adds to tidy up an unfinished turn is written there too.
    previous = sessions.path
    sessions.continue_in(session)
    try:
        # Raises ValueError, keeping the old conversation, if it's unusable.
        agent.restore(session.messages, session.usage, session.context_tokens)
    except ValueError:
        sessions.path = previous
        raise

    provider = agent.provider
    note = f"Resumed {session.id} ({ago(session.modified)}): {len(agent.messages)} messages."
    effort = f" at {session.effort} effort" if session.effort else ""
    if session.provider == provider.name and session.model:
        # Carry on with the model and effort it was using.
        if (session.model, session.effort) != (provider.model, provider.effort):
            provider.model, provider.effort = session.model, session.effort
            sessions.provider, sessions.model, sessions.effort = (
                provider.name,
                session.model,
                session.effort,
            )
            note += f" Using {session.model}{effort}, as it was."
    elif session.model:
        # It was with a different provider. Go back to that one if we can.
        _, switched = switch_provider(
            agent, session.provider, session.model, session.effort
        )
        if switched:
            note += f" Back on {session.provider}, using {session.model}{effort}, as it was."
        else:
            note += f" It was using {session.provider}'s {session.model}, which isn't available now; continuing with {provider.model}."
    return note + " Files may have changed since."


def session_label(session: SavedSession) -> str:
    # What it was about comes first: that's what you recognise it by.
    return f"{ago(session.modified):<14}  {session.title}   [{session.id}]"


def ago(when: datetime, now: datetime | None = None) -> str:
    seconds = int(((now or datetime.now()) - when).total_seconds())
    for size, unit in ((86400, "day"), (3600, "hour"), (60, "minute")):
        if seconds >= size:
            count = seconds // size
            return f"{count} {unit}{'' if count == 1 else 's'} ago"
    return "just now"


def _remember(memory: Memory | None, note: str) -> CommandResult:
    if memory is None:
        return CommandResult("Memory files are switched off.", is_error=True)
    if not note:
        return CommandResult(
            "Say what to remember: /remember run the tests with make check",
            is_error=True,
        )
    try:
        path = memory.remember(note)
    except (OSError, ToolError) as e:
        return CommandResult(f"couldn't save that: {e}", is_error=True)
    return CommandResult(
        f"Added to {memory.shown(path)}. It's on disk now, and Wren will see it from the next "
        "conversation on (/clear, or restart)."
    )


def _usage(agent: Agent) -> str:
    u = agent.usage
    lines = [
        f"This conversation: {u.sent_tokens:,} tokens in · {u.output_tokens:,} out",
        f"  of the input, {u.cache_read_tokens:,} were read from the cache (billed at a fraction of the price)",
        f"Conversation now: {context_meter(agent)}",
        *_budget_explained(agent),
        "",
        # Wren's record of how it sends requests, set when it started.
        f"Paid for by: {getattr(agent.provider, 'billing_note', '') or agent.provider.billing}",
        f"Model asked for: {agent.provider.model}",
        # This line is the provider's word, not ours. If /model is really
        # working, it changes after the next reply.
        f"Last reply came from: {agent.answered_by or '(no reply yet)'}  (as reported by {agent.provider.name})",
        "",
        f"Effort asked for: {effort_name(agent, explain=True)}",
        *_effort_evidence(agent),
    ]
    return "\n".join(lines)


def context_meter(agent: Agent) -> str:
    """How big the conversation is, against the budget: "12,400 tokens, 8% of 150,000"."""
    size = f"{agent.context_tokens:,} tokens"
    budget = (
        agent.context_budget
    )  # read once: a worker may look up the window meanwhile
    if not budget:
        return size
    return f"{size}, {budget_used(agent, budget)} of the {budget:,} budget"


def no_budget_reason(agent: Agent) -> str:
    """Why there's no budget to measure the conversation against, in a few words."""
    if agent.context_cap == 0:
        return "compaction off"
    if agent.context_window:
        return "no room after reply reserve and margin"
    if agent.context_window_checked:
        return "window unknown: never compacted"
    return "window not looked up yet"


def _budget_explained(agent: Agent) -> list[str]:
    """For /usage: the model's window, where that number came from, and
    how the budget follows from it."""
    # Budget before window: a window found meanwhile can't then be missing below.
    budget, window, cap = agent.context_budget, agent.context_window, agent.context_cap
    source = getattr(agent.provider, "context_window_source", "")
    if window:
        shown = f"Context window: {window:,} tokens" + (
            f"  ({source})" if source else ""
        )
    elif agent.context_window_checked:
        shown = f"Context window: not known for {agent.provider.model}"
    else:
        shown = "Context window: not looked up yet (Wren asks at the start of the next turn)"
    if cap == 0:
        why = "Compacts: never by itself (--context-budget 0); /compact still works"
    elif window and not budget:
        why = "Compacts: never by itself because the reply reserve and margin use the whole window; /compact still works"
    elif not budget:
        why = "Compacts: never by itself, since the window isn't known; /compact still works"
    elif budget == cap:
        why = f"Compacts at: {budget:,} tokens, your --context-budget"
    else:
        # A non-zero budget not supplied by the cap must come from the window.
        assert window is not None  # noqa: S101 - states the budget invariant
        margin = int(window * COMPACTION_MARGIN)
        why = (
            f"Compacts at: {budget:,} tokens: the window, less {agent.max_tokens:,} for a reply "
            f"and {margin:,} ({COMPACTION_MARGIN:.0%}) for a long turn to grow into"
        )
    return [shown, why]


def budget_used(agent: Agent, budget: int) -> str:
    """How much of the context budget (non-zero, read once by the caller)
    is used: "12%". A conversation that exists but rounds to nothing shows
    "<1%", because "0%" reads as "empty" or "not working"."""
    percent = round(100 * agent.context_tokens / budget)
    return "<1%" if percent == 0 and agent.context_tokens else f"{percent}%"


def compaction_note(event: Compacted) -> str:
    if event.error:
        return f"[couldn't compact the conversation: {event.error}. It is unchanged.]"
    return (
        f"[conversation compacted: about {event.before_tokens:,} → {event.after_tokens:,} tokens. "
        "Wren now works from its summary; /history shows it.]"
    )


def _auto(agent: Agent) -> str:
    permissions = agent.tools.permissions
    permissions.auto = not permissions.auto
    if not permissions.auto:
        return "Auto mode is off: Wren asks before every edit again." + _github_rules(
            agent
        )
    return f"Auto mode is on. {_auto_rules()}{_github_rules(agent)} /auto again turns it off."


def _github_rules(agent: Agent) -> str:
    if agent.tools.get("github_read") is None:
        return ""
    return " Supported GitHub reads via github_read run without asking; GitHub writes keep the shell's approval rules."


# Shared by /auto and /permissions. Sandboxed commands never ask (D117).
_SANDBOX_IN_WORDS = (
    "commands in the sandbox (no network, writes only inside the project)"
)


def _auto_rules() -> str:
    """What auto mode allows, in words. Shared by /auto and /permissions."""
    protected = ", ".join(
        name for name in PROTECTED if name != ".git"
    )  # Wren never writes .git at all
    if not sandbox_available():
        return (
            "Edits to files in this project go ahead without asking. There's no sandbox on this system, "
            f"so Wren still asks before every command, and before edits in {protected}."
        )
    return (
        f"Edits to files in this project go ahead without asking, as {_SANDBOX_IN_WORDS} always do. "
        "Wren still asks before a command outside the sandbox (installing packages, git commit or push), "
        f"and before edits in {protected}."
    )


def _permissions(agent: Agent) -> str:
    permissions = agent.tools.permissions
    if permissions.auto:
        rules, asks = f"Auto mode is on. {_auto_rules()}", "everything else"
    elif sandbox_available():
        rules = f"{_SANDBOX_IN_WORDS.capitalize()} run without asking."
        asks = "every edit, and every command outside the sandbox"
    else:
        rules, asks = "", "every edit and command"
    rules += _github_rules(agent)
    intro = f"{rules.strip()}\n\n" if rules else ""
    if not permissions.always:
        return f"{intro}Nothing is always allowed: Wren asks before {asks}."
    labels = "\n".join(f"  {label}" for label in permissions.always.values())
    return f"{intro}Allowed without asking, until you quit:\n{labels}"


def _history(agent: Agent) -> str:
    if not agent.messages:
        return "(empty: nothing said yet)"
    parts = []
    for i, message in enumerate(agent.messages, 1):
        parts.append(f"[{i}] {message.role}")
        parts.append(textwrap.indent(_describe(message), "    "))
    return "\n".join(parts)


def _describe(message: Message) -> str:
    parts = []
    for block in message.content:
        if isinstance(block, TextBlock):
            parts.append(block.text)
        elif isinstance(block, ToolUseBlock):
            parts.append(
                f"<tool_use id={block.id} {block.name} {json.dumps(block.input)}>"
            )
        elif isinstance(block, ToolResultBlock):
            error = " error" if block.is_error else ""
            parts.append(
                f"<tool_result for={block.tool_use_id}{error}> {shorten(block.content, 300)!r}"
            )
        elif isinstance(block, ReasoningBlock):
            parts.append("<reasoning: kept to send back to the model, not readable>")
    return "\n".join(parts)


# --- Text both front ends show ------------------------------------------------


def plain_call(call: ToolUseBlock) -> tuple[str, str]:
    """A tool call as a person would say it: (headline, detail).

    "Read src/app.py" is easier to follow at a glance than
    read_file(path='src/app.py'), and for a shell command the difference is
    larger still: the headline is the model's own sentence about what the
    command is for, and the detail is the command. /history still shows
    every call exactly as it was made.
    """
    args = call.input if isinstance(call.input, dict) else {}
    path, pattern = args.get("path"), args.get("pattern")
    if call.name == "shell" and isinstance(args.get("command"), str):
        said = args.get("description")
        headline = (
            shorten(" ".join(str(said).split()), 110) if said else "Run a command"
        )
        return headline, "$ " + shorten(" ".join(args["command"].split()), 200)
    if call.name == "github_read":
        number = args.get("number")
        return f"Read GitHub {args.get('repo', '?')}" + (
            f" #{number}" if number else ""
        ), str(args.get("operation", "?"))
    if call.name == "read_file" and path:
        start = args.get("offset")
        return f"Read {path}" + (f" from line {start}" if start else ""), ""
    if call.name == "list_files":
        return f"List {pattern or '*'}" + (f" in {path}" if path else ""), ""
    if call.name == "search" and pattern:
        return f"Search for {shorten(repr(pattern), 60)}" + (
            f" in {path}" if path else ""
        ), ""
    if call.name == "edit_file" and path:
        return f"Edit {path}", ""
    if call.name.startswith("mcp__"):
        # mcp__github__create_issue: the model's reason leads, as for the shell.
        server, _, tool = call.name.removeprefix("mcp__").partition("__")
        said = args.get("wren_reason")
        headline = shorten(" ".join(str(said).split()), 110) if said else f"Use {tool}"
        return headline, f"MCP: {tool} on {server}"
    if call.name == "write_file" and path:
        return f"Write {path}", ""
    return format_call(call), ""  # a tool we have no words for: show the call itself


def format_call(call: ToolUseBlock) -> str:
    """A tool call written like a Python call: read_file(path='app.py')."""
    args = ", ".join(
        f"{key}={shorten(repr(value), 60)}" for key, value in call.input.items()
    )
    return f"{call.name}({args})"


def shorten(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 1] + "…"
