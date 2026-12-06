"""shell: run a command, the tool for everything there's no dedicated tool for.

Tests, git, builds, linters, package managers: nobody can write a dedicated
tool for each, so a coding agent needs a way to run commands. It is also by
far the most powerful thing Wren can do, and four facts follow from that.

1. The fence doesn't apply. The file tools check every path against the
   working directory. A command is just a string handed to your shell, and
   `rm -rf ~` is a perfectly valid string. So on macOS every command runs
   in a sandbox (sandbox.py): the operating system lets it write only
   inside the working directory and temp folders, and gives it no network.
   A command in the sandbox runs without a question: the operating system
   enforces what you'd be asked to judge (D117). A command that needs more
   (installing packages, `git commit`, `git push`) has to ask for
   `outside_sandbox`, and is always asked about, even in auto mode.
   Elsewhere there's no sandbox yet, and the protection is you: every
   command is shown to you before it runs.

2. "Always allow" has to be careful. You can approve a command's first word
   for the session ("always allow `pytest`"). But `pytest; rm -rf ~` also
   starts with pytest. So that offer is only made, and only honoured, for
   commands with no shell syntax that could chain or redirect. Anything
   cleverer is asked about every time. See `command_word`.

3. Commands can hang. A test that waits for input or a server that never
   exits would freeze the whole agent, so every command has a timeout, gets
   no keyboard input, and is killed together with anything it started. It
   checks `ctx.should_stop` a few times a second while it waits.

4. A command can be unreadable. `grep -rl TODO src | xargs sed -i ...` is a
   fine thing to run and a hopeless thing to be asked about: approving what
   you can't read isn't approval. So the model has to say, in plain English,
   what each command is for, and that sentence leads the permission prompt.
   It's the model's own claim, and a model can be wrong or misled, so the
   command itself is always shown with it. The sentence is there to help
   you read the command, not to be believed in its place.

Each command runs in a fresh shell: `cd` and variables don't carry over to
the next call. That's simpler and more predictable than keeping one shell
session alive, at the cost of the model writing `cd sub && make` sometimes.
"""

from __future__ import annotations

import os
import shlex
import signal
import subprocess
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, wait
from typing import IO

from pydantic import Field

from wren.tools import sandbox
from wren.tools.base import Tool, ToolContext, ToolError, ToolInput, ToolResult
from wren.tools.permissions import PermissionRequest

DEFAULT_TIMEOUT = 120
MAX_TIMEOUT = 600
MAX_OUTPUT_CHARS = 20_000
POLL_SECONDS = 0.2

_SHELL_SYNTAX = set(";&|`$<>(){}\n\r\\")

_PROTECTED = ", ".join(sandbox.PROTECTED)

_SANDBOX_RULES = (
    "Commands run in a sandbox: they can read files, but can write only inside the working directory "
    f"and temp folders (not {_PROTECTED}, in any folder), and have no network. For a command that needs more, such as "
    "installing packages, git commit or git push, set outside_sandbox; the user is always asked about those. "
)
SANDBOX_NOTE = (
    "[This command ran in the sandbox: no network, and writes only inside the working directory and temp "
    f"folders, not {_PROTECTED} in any folder. If that is why it failed, run it again with outside_sandbox set to true. "
    "The user will be asked.]"
)


class Shell(Tool):
    name = "shell"
    description = (
        "Run a shell command in the working directory and return its output (stdout and stderr together) "
        "and its exit code if it failed. Use it to run tests, git, builds and other programs. "
        "Each call starts a fresh shell, so 'cd' and variables do not carry over between calls: "
        "chain with && when you need to. Commands get no keyboard input, so avoid anything interactive, "
        f"and are stopped after the timeout ({DEFAULT_TIMEOUT} seconds unless you set it). "
        "Don't start servers or other programs that never exit. "
        "Use github_read instead for supported GitHub reads: it needs no approval. "
        + (_SANDBOX_RULES if sandbox.available() else "")
        + "Prefer list_files, read_file, search and edit_file to ls, cat, grep and sed: their output is "
        "shaped for you and they need less approval. The user may be asked to approve a command, and sees "
        "your description first: without a clear one they can't judge the command, and will likely decline."
    )

    class Input(ToolInput):
        description: str = Field(
            min_length=5,
            description=(
                "What this command does and why, in one plain-English sentence that someone who "
                "doesn't read shell could act on. Say what it will change, if anything. "
                "For example: 'Count the lines in every Python file under src, to find the largest.' "
                "or 'Delete the build folder so the next build starts clean.'"
            ),
        )
        command: str = Field(description="The command line to run.")
        timeout: int = Field(
            DEFAULT_TIMEOUT,
            ge=1,
            le=MAX_TIMEOUT,
            description="Seconds to wait before stopping the command.",
        )
        outside_sandbox: bool = Field(
            False,
            description=(
                "Run without the sandbox, with network access and everything the user can do. "
                "Only for a command the sandbox would stop. The user is always asked first."
            ),
        )

    def permission(self, args: Input, ctx: ToolContext) -> PermissionRequest | None:
        if not args.command.strip():
            raise ToolError("command is empty.")
        if _sandboxed(args):
            return None
        word = command_word(args.command)
        if sandbox.available():
            title, scope = (
                "Run a shell command outside the sandbox",
                f"shell-outside:{word}",
            )
            label = f"commands starting with `{word}`, outside the sandbox"
        else:
            title, scope, label = (
                "Run a shell command",
                f"shell:{word}",
                f"commands starting with `{word}`",
            )
        return PermissionRequest(
            title=title,
            explanation=args.description.strip(),
            detail=args.command,
            scope=scope if word else None,
            scope_label=label if word else "",
        )

    def run(self, args: Input, ctx: ToolContext) -> ToolResult:
        sandboxed = _sandboxed(args)
        command = sandbox.command(args.command, ctx.root) if sandboxed else args.command
        output, exit_code, stopped = _run(
            command, ctx.root, args.timeout, ctx.should_stop
        )

        count = len(output.splitlines())
        size = (
            "no output"
            if count == 0
            else "1 line"
            if count == 1
            else f"{count:,} lines"
        )
        content = output.rstrip("\n") or "(no output)"

        if stopped == "timeout":
            content += f"\n\n[Stopped: the command was still running after {args.timeout} seconds.]"
            return ToolResult(
                content, summary=f"timed out after {args.timeout}s", is_error=True
            )
        if stopped == "cancelled":
            content += "\n\n[Stopped by the user before it finished. It may have partly completed.]"
            return ToolResult(content, summary="stopped", is_error=True)
        if exit_code != 0:
            content += f"\n\n[Exit code {exit_code}]"
            if sandboxed:
                content += f"\n{SANDBOX_NOTE}"
            return ToolResult(content, summary=f"exit {exit_code} · {size}")
        return ToolResult(content, summary=size)


# D157: permission() and run() both decide with this, so what you're asked about is what runs.
def _sandboxed(args: Shell.Input) -> bool:
    return sandbox.available() and not args.outside_sandbox


def command_word(command: str) -> str | None:
    if _SHELL_SYNTAX & set(command):
        return None
    try:
        words = shlex.split(command)
    except ValueError:
        return None
    if not words or "=" in words[0]:
        return None
    return words[0]


def _run(
    command: str | list[str],
    cwd,
    timeout: float,
    should_stop: Callable[[], bool],
    *,
    env: dict[str, str] | None = None,
    head_limit: int | None = None,
) -> tuple[str, int, str | None]:
    posix = os.name == "posix"
    process = subprocess.Popen(  # noqa: S603 - sandboxed/approved shell, or fixed read-only tool arguments
        command,
        shell=isinstance(command, str),
        cwd=cwd,
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        errors="replace",
        start_new_session=posix,
    )
    deadline = time.monotonic() + timeout
    assert process.stdout is not None  # noqa: S101 - stdout=PIPE above
    stopped = None
    with process.stdout as pipe, ThreadPoolExecutor(max_workers=1) as reader:
        output = reader.submit(_read_output, pipe, head_limit)
        try:
            while True:
                wait([output], timeout=POLL_SECONDS)
                if output.done():
                    try:
                        return output.result(), process.wait(timeout=POLL_SECONDS), None
                    except subprocess.TimeoutExpired:
                        pass

                if should_stop():
                    stopped = "cancelled"
                elif time.monotonic() >= deadline:
                    stopped = "timeout"
                if stopped:
                    _kill(process, posix)
                    break
            return output.result(), process.wait(), stopped
        except BaseException:
            _kill(process, posix)
            process.wait()
            raise


def _read_output(pipe: IO[str], head_limit: int | None) -> str:
    kept = ""
    total = 0
    while chunk := pipe.read(8192):
        total += len(chunk)
        if head_limit is None:
            kept = (kept + chunk)[-MAX_OUTPUT_CHARS:]
        elif len(kept) < head_limit:
            kept += chunk[: head_limit - len(kept)]
    if head_limit is None and total > MAX_OUTPUT_CHARS:
        return (
            f"[Output truncated: showing the last {MAX_OUTPUT_CHARS:,} of {total:,} characters.]\n"
            + kept
        )
    return kept


def _kill(process: subprocess.Popen, posix: bool) -> None:
    try:
        if posix:
            # D157: the whole group: killing only the shell leaves its children holding the pipe.
            os.killpg(process.pid, signal.SIGKILL)
        else:
            process.kill()
    except ProcessLookupError:
        pass
