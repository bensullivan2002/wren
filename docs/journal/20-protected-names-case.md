# 20. Protected names, whatever their case

Writing a full deep dive on permissions turned up a gap. The file tools kept `.git`, `.envrc`, `.vscode` and the rest safe only when the model spelled them in lower case. This entry covers why that mattered, the fix (D171), and a smaller display bug found the same way.

## The gap

Two checks in `tools/files.py` guard writes. `resolve_for_writing` refuses anything inside `.git` (D30). `runs_by_itself` marks an edit as uncontained if any part of its path is one of `PROTECTED`, so auto mode asks about it and "always" isn't offered (D105). Both compared names exactly:

```python
if ".git" in target.relative_to(ctx.root).parts:
...
return any(part in PROTECTED for part in path.relative_to(ctx.root).parts)
```

On a Mac, the disk is case-insensitive by default: `.GIT/hooks/pre-commit` and `.git/hooks/pre-commit` are the same file. `Path.resolve()` follows symlinks and `..`, but it keeps the spelling you gave it. So, in a scratch repo:

```
.git/hooks/pre-commit        refused: inside .git
.GIT/hooks/pre-commit        write allowed, contained=True
.VSCODE/tasks.json           write allowed, contained=True
.Envrc                       write allowed, contained=True
```

In auto mode, a model that was confused, or misled by text planted in a file, could write a git hook without a question. Your next `git commit` would then run it outside the sandbox. The sandbox itself was fine: Seatbelt checks the file the kernel actually opens, and refused all three. That's defence in depth working. One layer had a hole, and the layer under it held, but only for shell commands.

## The fix

Compare folded names:

```python
_PROTECTED = frozenset(name.casefold() for name in PROTECTED)

def runs_by_itself(ctx: ToolContext, path: Path) -> bool:
    return any(name in _PROTECTED for name in _names(ctx, path))

def _names(ctx: ToolContext, path: Path) -> list[str]:
    return [part.casefold() for part in path.relative_to(ctx.root).parts]
```

It applies on every system, not only on case-insensitive disks. Finding out how a disk compares names would take a probe, and being stricter on Linux costs nothing.

## Python worth knowing

**`casefold()` versus `lower()`.** Both work for ASCII names like these. `casefold()` is the one meant for comparing, rather than for display: it also folds letters that `lower()` leaves alone, such as `"ß".casefold() == "ss"`. Use it whenever the question is "are these the same name?"

**A test that fails without the fix.** The new cases (`.GIT/hooks/pre-commit`, `.ENVRC`, `.VSCode/tasks.json`, `sub/.Claude/settings.json`) were run against the old code first: four failed. A test that passes with the bug still in place proves nothing (journal 17).

## The smaller bug: `$ ` before JSON

The app's `PermissionPrompt` put `$ ` before a request's detail whenever there was an explanation, taking that to mean "this is a shell command". MCP requests have an explanation too (`wren_reason`, D141), so their JSON arguments appeared as `$ {"path": ...}`. Now the shell says outright that its detail is a command, with `PermissionRequest.is_command`, and the app checks that. Guessing a fact from another field works only until a second tool uses that field for something else.

## Things to try

1. In a scratch project, `uv run wren --provider fake`, then `/auto`. Type `write .Envrc hello` and see that it's asked about, with no "always" offered.
2. `uv run pytest tests/test_tools.py -k contained_unless -v`: one line per path, showing which are contained.

## Known limits

- A project that really has a folder named `.Git` or `.VSCode` on a case-sensitive disk is treated as protected.
- Unicode look-alikes (a Cyrillic `е` in `.еnvrc`) aren't the same file on any disk, so they don't need catching. Unicode normalization (NFC versus NFD), which APFS also ignores, isn't handled. None of the protected names contain characters affected by it.
