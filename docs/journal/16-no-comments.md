# 16. Code without comments

Until now Wren's rule was "comments teach the non-obvious". This step reverses it (D149). The code now carries one docstring per module, saying why the module exists, and nothing else. The reasons that used to sit beside the code are in `docs/DECISIONS.md`, as D150 to D162, grouped by area. A check stops new comments from creeping back.

## The ideas

**Comments rot, and nothing notices.** A test fails when the code changes under it. A comment just goes on saying what used to be true. The audit found comments describing fields that had moved, a CI note ("add Type check after its first successful run") for a check that was already required, and a block in `Agent.__init__` whose first half explained `_partial_text` and friends, three lines away from them, with the journal's comment between. None of it was wrong when written.

**Four kinds of comment.** Every one of the 1,728 comments (outside the module docstrings) was one of these:

- a *tautology*: `self.max_steps = max_steps  # the most model calls in one turn`. The name says it. Deleted.
- *stale*: it describes code that has changed. Deleted.
- an *excuse*: it lets a known gap stand. `files.py` had "Reading .gitignore properly would be better; it's on the list for later." A comment is a poor place for a to-do: it's never scheduled, and it makes the gap look handled. Deleted, and filed as [issue #50](https://github.com/bensullivan2002/wren/issues/50).
- a *decision record*: a choice the code can't explain. Why `run_turn` catches `BaseException`, why the OpenAI schema says `"strict": False` outright. Moved to DECISIONS.md.

Most were the last kind. That's what a learning project's comments should be, and why they were worth moving, not deleting.

**Pointers, where forgetting would cost.** Some reasons guard against a change that looks like an improvement. `Path.resolve()` must come before the root check, or `..` escapes. `mcp_servers` waits with `concurrent.futures.wait()`, not `future.result(timeout=...)`. For these, one line stays, naming the decision:

```python
        # D159: wait(), not result(timeout=...): since 3.11 a server's own TimeoutError would look like ours.
        concurrent.futures.wait([ready for _, ready, _ in waiting], timeout=timeout)
```

There are 28, against 1,728 before.

**A ratchet, not a big bang.** `comment-baseline.json` lists every comment still allowed, one by one, by file and text (not line, so moving code doesn't trip it). The `no-comments` hook and CI fail on any comment not in it. Deleting a comment means pruning its entry (`baseline --update`, which can only remove), so it can't quietly come back. And CI compares the baseline with `main`'s copy, so regenerating it to let a comment in fails too. The list can only shrink. The same idea suits any rule you can't apply everywhere at once: lint rules, type checking, test coverage.

## Python worth knowing

**`tokenize` finds comments; a regex can't.** `#` inside a string isn't a comment, and a regex doesn't know where strings are. The tokenizer does, because it's the one Python itself uses:

```python
for tok in tokenize.generate_tokens(io.StringIO(src).readline):
    if tok.type == tokenize.COMMENT:
        ...  # tok.start is (row, column); tok.line is the whole line
```

**A docstring is just the first statement.** `ast` shows it as an `Expr` holding a string `Constant`, as the first item of a `def`'s or `class`'s `body`. Delete it from a function whose body is nothing else, and the function becomes invalid Python. So the deletion leaves `...` (for a class, `pass`): the `Provider` protocol's methods are now `def efforts(self) -> list[str]: ...`.

**Some docstrings are data.** The demo MCP server's tools are described by their docstrings: `@server.tool()` sends them to the client. Deleting one changes what the model is told. Search for `__doc__`, `inspect.getdoc` and decorators like that before deleting docstrings anywhere.

## Things to try

1. Add `# hello` to any file in `src/`, then run `pre-commit run no-comments --all-files`. It fails, naming the line.
2. Delete a pointer (say `D153` in `auth/store.py`), and run the hook again. It fails until you prune: `python3 .claude/skills/delete-comment/scripts/comments.py baseline --baseline comment-baseline.json --update`.
3. Pick a pointer, read the decision it names, and decide whether the code would be safe without it.
4. In Claude Code, run `/delete-comment` on one module to see the audit as a repeatable process.

## Known limits

- Reading a module no longer explains it. ARCHITECTURE.md and DECISIONS.md do, so learning a part now means reading two places. The pointers bridge the sharpest edges only.
- The scanner is a lexer, not a parser. It's right for Python, YAML and TOML here, but for a new language, read what it reports.
- Markdown, JSON and the lock file aren't scanned: they have no comments, or aren't code.
- The baseline check against `main` starts working once this branch merges: until `main` has a baseline, there's nothing to compare with.

## What's next

Issue #50, then the 28 pointers: each is a candidate for a test that makes it unnecessary. A test that fails when `resolve()` moves after the check says more than a comment can.
