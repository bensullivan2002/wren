"""Helpers shared by the file tools: keeping paths inside the working
directory, walking folders, spotting binary files, matching globs, and
reading and writing text without disturbing it."""

from __future__ import annotations

import difflib
import os
import re
import subprocess
from collections.abc import Iterator
from pathlib import Path

from wren.tools.base import ToolContext, ToolError
from wren.tools.sandbox import PROTECTED

IGNORED_DIRS = frozenset(
    {
        ".git",
        ".hg",
        ".svn",
        "node_modules",
        ".venv",
        "venv",
        "__pycache__",
        ".mypy_cache",
        ".pytest_cache",
        ".ruff_cache",
        ".tox",
    }
)

_PROTECTED = frozenset(name.casefold() for name in PROTECTED)


def resolve(ctx: ToolContext, path: str) -> Path:
    candidate = (ctx.root / path).resolve()
    if not candidate.is_relative_to(ctx.root):
        raise ToolError(
            f"'{path}' is outside the working directory ({ctx.root}). "
            "Wren's tools can only access files inside it."
        )
    return candidate


def resolve_for_writing(ctx: ToolContext, path: str) -> Path:
    target = resolve(ctx, path)
    if ".git" in _names(ctx, target):
        raise ToolError(
            f"'{path}' is inside .git, which Wren's tools never write to. Use git commands instead."
        )
    return target


def runs_by_itself(ctx: ToolContext, path: Path) -> bool:
    return any(name in _PROTECTED for name in _names(ctx, path))


def _names(ctx: ToolContext, path: Path) -> list[str]:
    return [part.casefold() for part in path.relative_to(ctx.root).parts]


def is_inside(ctx: ToolContext, path: Path) -> bool:
    return path.resolve().is_relative_to(ctx.root)


def shown(ctx: ToolContext, path: Path) -> str:
    return path.relative_to(ctx.root).as_posix()


def walk(base: Path, ctx: ToolContext) -> Iterator[tuple[Path, list[str], list[str]]]:
    ignored = git_ignored(base)
    for dirpath, dirnames, filenames in os.walk(base):
        ctx.check_stop()
        folder = Path(dirpath).relative_to(base)
        if ignored is None:
            dirnames[:] = sorted(d for d in dirnames if d not in IGNORED_DIRS)
        else:
            dirnames[:] = sorted(
                d
                for d in dirnames
                if d != ".git" and (folder / d).as_posix() not in ignored
            )
            filenames = [f for f in filenames if (folder / f).as_posix() not in ignored]
        yield Path(dirpath), dirnames, sorted(filenames)


def git_ignored(base: Path) -> set[str] | None:
    try:
        result = subprocess.run(
            [  # noqa: S607 - git from the PATH, as in your terminal
                "git",
                "-c",
                "core.fsmonitor=false",
                "ls-files",
                "--others",
                "--ignored",
                "--exclude-standard",
                "--directory",
                "-z",
            ],
            cwd=base,
            capture_output=True,
            timeout=10,
            env={**os.environ, "GIT_OPTIONAL_LOCKS": "0"},
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if result.returncode != 0:
        return None
    paths = result.stdout.decode("utf-8", "surrogateescape").split("\0")
    return {path.rstrip("/") for path in paths if path}


def is_binary(path: Path) -> bool:
    with path.open("rb") as f:
        return b"\0" in f.read(8192)


def glob_to_regex(pattern: str) -> re.Pattern[str]:
    out, i = [], 0
    while i < len(pattern):
        if pattern.startswith("**/", i):
            out.append("(?:.*/)?")
            i += 3
        elif pattern.startswith("**", i):
            out.append(".*")
            i += 2
        elif pattern[i] == "*":
            out.append("[^/]*")
            i += 1
        elif pattern[i] == "?":
            out.append("[^/]")
            i += 1
        else:
            out.append(re.escape(pattern[i]))
            i += 1
    return re.compile("".join(out))


def clip(line: str, limit: int) -> str:
    if len(line) <= limit:
        return line
    return f"{line[:limit]}… [{len(line) - limit:,} more characters]"


def read_text(path: Path, name: str) -> tuple[str, str]:
    raw = path.read_bytes()
    if b"\0" in raw[:8192]:
        raise ToolError(
            f"{name} looks like a binary file, so it can't be edited as text."
        )
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise ToolError(
            f"{name} isn't valid UTF-8 text, so it can't be edited safely."
        ) from None
    newline = "\r\n" if "\r\n" in text else "\n"
    return text.replace("\r\n", "\n"), newline


def write_text(path: Path, text: str, newline: str = "\n") -> None:
    if newline != "\n":
        text = text.replace("\n", newline)
    path.write_bytes(text.encode("utf-8"))


def diff(old: str, new: str, name: str) -> str:
    lines = difflib.unified_diff(
        old.splitlines(),
        new.splitlines(),
        fromfile=f"a/{name}",
        tofile=f"b/{name}",
        lineterm="",
    )
    return "\n".join(lines)


def diff_summary(old: str, new: str) -> str:
    added = removed = 0
    for line in difflib.ndiff(old.splitlines(), new.splitlines()):
        added += line.startswith("+ ")
        removed += line.startswith("- ")
    return f"+{added} −{removed}"


def numbered(lines: list[str], first: int, max_chars: int = 500) -> str:
    return "\n".join(
        f"{number:>6}\t{clip(line, max_chars)}"
        for number, line in enumerate(lines, first)
    )
