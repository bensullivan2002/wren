"""Permissions: asking the user before a tool changes anything.

Until step 3, every tool was read-only, so the worst a confused model could
do was waste tokens. Now tools can edit files and run commands, and the model
is still just predicting text: it can misunderstand, or be misled by something
it read in a file. So the harness puts a person between the model's request
and the action.

How it fits together:

  * A tool that changes things describes what it's about to do, as a
    `PermissionRequest` (see `Tool.permission`). Read-only tools return None
    and are never asked about. So does the shell for a command that will
    run in the sandbox (sandbox.py): the operating system enforces what a
    question would only ask about (D117).
  * The registry hands the request to `Permissions.allows()` before running
    the tool.
  * `Permissions` either already knows the answer (you said "always" earlier
    this session, or auto mode is on and the request is contained) or asks,
    through a callback the front end supplies.

The callback is what keeps this module free of `input()` and `print()`: the
REPL decides how a question looks, exactly as it decides how events look.

Auto mode (`/auto`) is for when asking has stopped working: prompts that
come every few seconds get approved without being read, and then they
protect nothing. In auto mode, a request the tool marks as `contained` goes
ahead without a question: an edit to an ordinary file in the project.
Containment is a fact about the request that Wren itself establishes, never
the model's claim, so the model can't argue its way into it. Everything else
is still asked about.

"Always" answers and auto mode live in memory and are forgotten when Wren
exits.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from enum import Enum
from pathlib import Path


@dataclass
class FileChange:
    path: Path
    before: str | None
    after: str


@dataclass
class PermissionRequest:
    title: str
    detail: str

    explanation: str = ""

    scope: str | None = None
    scope_label: str = ""

    change: FileChange | None = None

    contained: bool = False


class Decision(Enum):
    ALLOW = "allow"
    ALWAYS = "always"
    DENY = "deny"


Asker = Callable[[PermissionRequest], Decision]


class Permissions:
    def __init__(self, ask: Asker | None = None) -> None:
        self.ask = ask
        self.always: dict[str, str] = {}
        self.auto = False

    def allows(self, request: PermissionRequest) -> bool:
        if self.auto and request.contained:
            return True
        if request.scope is not None and request.scope in self.always:
            return True
        # D158: nobody to ask means no, so a wiring mistake can't become an unapproved edit.
        if self.ask is None:
            return False
        decision = self.ask(request)
        if decision is Decision.ALWAYS and request.scope is not None:
            self.always[request.scope] = request.scope_label
        return decision is not Decision.DENY
