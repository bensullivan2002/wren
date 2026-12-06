# 18. Changing type checkers (issue #59)

basedpyright did its job (journal 14), but two Rust type checkers, ty and Pyrefly, have reached 1.x and run about ten times faster. Before replacing a safety check, you want evidence that the replacement catches at least as much. So the three were compared before choosing (D166).

## Test the checker against old bugs

A checker's count on clean code tells you little: it might be quiet because it's blind. The fairer test is to run each one on code you *know* had problems. Journal 14's fifteen findings were fixed in one commit, so its parent is a ready-made test set:

```bash
git archive e1b7e76^ src | tar -x -C /tmp/pre
```

One trap: the first run said both basedpyright and ty found "missing argument `ctx`" in `list_files.py`, but the old code had no such bug. Wren is installed in editable mode, so `import wren.tools.files` resolved to *today's* `src/`, not the old copy. Every checker had to be told to search the old `src/` first. When a comparison looks surprising, check what each tool actually read.

## Lists are invariant, again

Both new checkers found a bug basedpyright misses on today's code:

```python
answers: list[Block] = []
for call in last.tool_uses:
    ...
    answers.append(finished.get(call.id) or ToolResultBlock(call.id, unfinished, is_error=True))
self._add(Message("user", answers))
```

Without the annotation, `answers` is inferred as `list[ToolResultBlock]` from what's appended. `Message` wants `list[Block]`, and a `list[ToolResultBlock]` isn't one: a list is something you can put things into, and `Message` could put a `TextBlock` in it. basedpyright infers `list[Unknown]` from a bare `[]` and lets it through. The fix is one annotation that says what the list is for.

## `@contextmanager` wants a Generator

```python
@contextmanager
def locked(self) -> Generator[None, None, None]:
    with self._locked(self._lock_path):
        yield
```

`contextmanager` calls `.close()` on the generator, or throws into it, when the `with` block ends. `Iterator` promises neither, which is the same point journal 14 made about `closing()`. Typeshed now marks the `Iterator` form as deprecated. With Python 3.10 as the target, all three type arguments must be written out: the defaults arrived in 3.13.

## Pragmas are directives, not comments

The two `mcp_tool.py` ignores became `# pyrefly: ignore[read-only] - reason`. The comment scanner (D149) treats tool pragmas as directives, so they need no baseline entry, but it didn't know `pyrefly:` yet. That's one word in a regular expression, and a test case that fails without it.

## Things to try

1. `uv run pyrefly check --python-platform win32` shows why Wren is POSIX-only.
2. Delete the `answers` annotation and run `uv run pyrefly check`, then `uvx basedpyright` (install it ad hoc), and see which one notices.
3. `uv run pyrefly check src tests --search-path tests` gives a feel for the work of type-checking the tests.

## Known limits

- There's no "all platforms" mode: `sys.platform` is checked as Linux, which covers macOS too.
- Pyrefly's defaults aren't basedpyright's standard mode. It missed two inference cases basedpyright caught (D166).
- `tests/` is still unchecked.
