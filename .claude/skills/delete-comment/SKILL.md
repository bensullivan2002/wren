---
name: delete-comment
description: Audit and retire code comments in Wren. Classifies every comment as tautology, stale, excuse or decision record; deletes the noise, files GitHub issues for the workarounds the comments excuse, moves decisions into docs/DECISIONS.md, prunes comment-baseline.json, and reports the lines removed. Use whenever someone wants to delete, clean up, audit or ban comments in Wren, move rationale out of comments, or check why the no-comments check failed.
---

# Delete comments (Wren)

Wren's code has no comments except each module's docstring (D149). Reasons live in
`docs/DECISIONS.md`. `comment-baseline.json` lists the comments still allowed, and it
only shrinks. This skill retires the ones that remain, or audits a change that
added some.

The scanner is `scripts/comments.py` (Python 3, no dependencies); its tests are
`scripts/test_comments.py`. Run everything from the repository root, in a worktree
(CLAUDE.md), never the main checkout.

## 1. Inventory

```bash
S=.claude/skills/delete-comment/scripts
python3 $S/comments.py scan --baseline comment-baseline.json          # every comment, exempt ones marked
python3 $S/comments.py check . --baseline comment-baseline.json       # what isn't allowed
python3 $S/comments.py estimate --baseline comment-baseline.json      # lines that deleting would shed
```

The scanner reads only files git tracks, so `git add` new files first. It is a
lexer, not a parser: read each comment in its context before acting on it.

## 2. Classify

Exempt (keep, never baseline by hand; the baseline's `exceptions` cover them):
module docstrings; `# noqa: CODE - reason`, `# type:`, `# pyright:` and `# pyrefly:` directives
(D110); `# vX.Y.Z` after a pinned action commit (Dependabot reads it); the generated
SVG in `docs/images/`. Docstrings that code reads are baselined, not deleted: the
demo MCP server's tool descriptions, and the fixture in `tests/test_tools.py`
proving a docstring doesn't reach the model. Check for others with
`grep -rn "__doc__\|getdoc\|@server.tool" src tests`.

Then each comment is one of:

| Kind | Evidence | Action |
| --- | --- | --- |
| Tautology | The code already says it. | Delete. |
| Stale | The code, tests or history contradict it. | Check which detail is wrong, then delete. |
| Excuse | It lets a workaround stand ("for now", "later", "TODO", "hack"). | File or reuse a GitHub issue, then delete. |
| Decision record | A non-obvious choice: why this, why not the obvious thing, what breaks if it changes. | Move to `docs/DECISIONS.md`, then delete. |

When torn between tautology and decision record, choose decision record. A comment
saying "this looks wrong but is load-bearing" is always a decision record.

## 3. Act

**Issues.** `gh issue create --label enhancement` (or `bug`). Say where the comment
was, the impact, and what "done" looks like. Group related workarounds into one
issue. Ask Ben first unless he has already said to file them. End the body with the
attribution line from the system prompt.

**Decisions.** Before writing a new entry, check whether an existing one already
holds it (`grep -n` the topic in `docs/DECISIONS.md`); if so, just delete the
comment. Otherwise add a bullet to the area's entry (D150 agent loop, D151 context,
D152 config and startup, D153 ChatGPT sign-in, D154 Anthropic, D155 OpenAI, D156
file tools, D157 shell and sandbox, D158 permissions and registry, D159 MCP, D160
saving things, D161 front ends, D162 tooling), naming the file and symbol. For a
new decision, append a numbered entry in the log's format: `### Dnnn. Title`, a line
`*Context · you|design*`, the choice and why, then `*Not chosen:*` and `*Cost:*`.
Write only what the code and history support; never invent a reason. If you can't
reconstruct one, leave the comment and say so.

**Tests, not pointers.** Where changing the choice could cause a regression,
make that change and run the module's tests. If nothing fails, write a test that
does, then check that it fails with the change in place (D164). Only if a test
can't do it (it would hang, or the thing is configuration) replace the comment
with one line, `# Dnnn: <the reason, in a few words>.`, which stays in the baseline.

**Deleting.** Watch the syntax around a deletion: a docstring that is a function's
whole body becomes `...` (a class's, `pass`), and an inline comment leaves code
behind it. Then:

```bash
python3 $S/comments.py baseline --baseline comment-baseline.json --update   # prunes; never adds
uv run pre-commit run --all-files
uv run pytest tests/test_<module>.py
```

Never regenerate the baseline with `--init` to make a check pass: CI compares it
with `main` and fails if it gained an entry. Changing `exceptions` or `scope` needs
`--allow-exception-changes` and Ben's agreement.

## 4. The ratchet

Already in place (D149): the `no-comments` pre-commit hook, and a step in CI's
"Lint and format" job that runs the scanner's tests and then
`comments.py check . --baseline comment-baseline.json --base-ref origin/main`.
If you change `scripts/comments.py`, run `python3 $S/test_comments.py`. Ruff
leaves these scripts alone, so they stay close to the skill they came from.

## 5. Report

Keep it short (Ben reads on his phone):
- counts per kind, and the exceptions kept;
- issues filed and decision entries added or extended, with links;
- comments deferred, each with its reason;
- the baseline's size before and after;
- lines shed: `estimate` before the change (gross, and achievable once exempt
  comments are taken off), and the real reduction from `git diff --numstat`,
  with the lines added to DECISIONS.md counted separately.
