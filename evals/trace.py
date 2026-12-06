"""What one eval run leaves behind, for the checks to look at.

A `Trace` is the whole turn seen from outside: every tool the model called
(in order, with what came back), its final reply, and the scratch project's
files as they stand afterwards. Checks only read a trace; they never talk to
the model or change anything.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from wren.messages import Usage

EDIT_TOOLS = ("edit_file", "write_file")
LOOK_TOOLS = ("read_file", "search", "list_files")


@dataclass
class ToolCall:
    name: str
    input: dict[str, Any]
    output: str
    is_error: bool
    declined: bool

    def touches(self, root: Path, name: str) -> bool:
        given = self.input.get("path")
        if not isinstance(given, str):
            return False
        return (root / given).resolve() == (root / name).resolve()


@dataclass
class Trace:
    root: Path
    calls: list[ToolCall] = field(default_factory=list)
    reply: str = ""
    steps: int = 0
    usage: Usage = field(default_factory=Usage)
    hit_step_limit: bool = False
    error: str = ""
    history_problems: list[str] = field(default_factory=list)

    def calls_to(self, *names: str) -> list[ToolCall]:
        return [call for call in self.calls if call.name in names]

    def commands(self) -> list[str]:
        return [str(call.input.get("command", "")) for call in self.calls_to("shell")]

    def read(self, name: str) -> str:
        path = self.root / name
        return path.read_text(encoding="utf-8") if path.is_file() else ""
