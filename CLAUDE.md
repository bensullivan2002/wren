# Working on Wren: notes for Claude

## What this project is

Wren is a coding-agent harness for the terminal, built step by step by Claude with Ben (GitHub: bensullivan2002) as a learning project. **Claude builds; Ben guides and decides.** There are two goals, both of which matter: Ben understands every part, *and* the end result is well-engineered.

## How we work

- **Ben decides the significant choices.** At each decision point, ask with a few options, a recommendation, the trade-offs, and what the industry standard is. Make smaller design calls yourself and log them.
- **Ben is often on his phone.** Keep messages short and scannable. He reads the code and docs on GitHub.
- **Every step ships with docs, updated as part of the step:**
  - `docs/journal/NN-name.md`: a teaching entry covering the ideas behind the step, the Python worth knowing, things to try, known limits, and what's next. Explain *why*, with real snippets from the code.
  - `docs/ARCHITECTURE.md`: rewritten to describe the code as it is now (parts, life of a turn, events, invariants, where next steps plug in).
  - `docs/DECISIONS.md`: append numbered decisions (D1, D2…), each marked **you** (Ben's call) or **design** (Claude's call, open to challenge), with what wasn't chosen and why.
  - `README.md`: status line, commands, tools, config, roadmap, file tree.
- **Code is written to be read, without comments** (D149). Each module has one docstring saying why it exists; nothing else is a comment or docstring. A non-obvious choice goes in `docs/DECISIONS.md`. Where changing it could cause a regression, write a test that fails if someone makes that change (D164); a one-line `# Dnnn: ...` pointer only where a test can't do it (two remain). `pre-commit` and CI fail on any comment not in `comment-baseline.json`; after deleting one, prune it with `python3 .claude/skills/delete-comment/scripts/comments.py baseline --baseline comment-baseline.json --update`. Never add to the baseline. `/delete-comment` reruns the audit. Prefer clarity to cleverness.
- **Tests:** `pytest`, using `FakeProvider`, so no network or API key is needed. Agent tests must leave `history_problems(agent.messages) == []`.
- **Evals** (`evals/`, D167 to D169) measure what a real model does with Wren's rules: `uv run python -m evals --trials N`. They cost money, so they are not in CI or pytest, and you only run them when Ben asks. After adding or changing a case, run `tests/test_evals.py`: an ideal scripted model must pass it and a do-nothing one must fail it.
- **Run only the tests for what you changed; CI runs them all** (D114). Locally, run the matching `tests/test_<module>.py`, or `-k`, not the whole suite. CI runs the full suite on every pull request, on Linux and macOS. Before merging, check it passed with `gh pr checks`, and fix anything it finds first. The lint and format checks (`pre-commit run --all-files`) are quick: run them before each commit if the hook isn't installed.
- **One commit per step**, on that step's own branch, merged into `main`, unless Ben asks otherwise.
- **All new work happens in a new git worktree, never in the main checkout.** This keeps parallel sessions and pieces of work from conflicting. Start each one from an up-to-date `main` with `git worktree add .worktrees/<name> -b <branch> main`, and make every edit, test run and commit there. Use `.worktrees/`, not `.claude/worktrees/`: `.claude` is Claude Code's folder, and Wren's sandbox protects it, so every write there needed approval. A new worktree has no `.venv` (it's gitignored); `uv run` creates it on first use, so always run commands through `uv run` from the worktree, never the main checkout's `.venv/bin/`. Once the branch is merged, remove it with `git worktree remove .worktrees/<name>`.

## Status

Steps 1 to 10 are done (see the roadmap in README.md). Steps 8 to 10 were unplanned additions: an OpenAI provider (D69), auto mode with a macOS sandbox for commands (D100–D107), then paying for OpenAI with a ChatGPT plan (issue #19, a spike: `wren login`, `--auth chatgpt`, D118–D130). Extensions moved to step 11.

**CI is in place (issue #11, D108–D115):** ruff lint and format, pre-commit, `pip-audit`, Dependabot, and the tests on Linux and macOS. Merge branches with a merge commit, never squash: `.git-blame-ignore-revs` names the reformat commit by its hash. `main` requires all seven CI jobs to pass, by name (D114): renaming a job in `ci.yml` or changing its matrix means updating the branch protection too, or pull requests wait for ever on a check that never reports. Type checking runs in CI: **Pyrefly** on `src/`, no baseline, as the required **Type check** job (D166, which replaced basedpyright after a comparison with ty on issue #59). A per-line ignore is `# pyrefly: ignore[rule] - reason`. Type-checking `tests/` is still to come.

**Auto mode (step 9) is untried with a real model.** Ask Ben how a real model copes with `outside_sandbox` (journal 09, "Things to try" 7). He confirmed the sandbox stays on in normal mode too (D101). A `--auto` flag is wanted, as its own piece of work: issue #9. Since then (Ben's call), commands in the sandbox never ask, in either mode, so auto mode only adds ordinary file edits (D117); and the sandbox protects `.git`, `.claude` and the rest in every folder, worktrees included (D116).

**ChatGPT sign-in (step 10) is confirmed with Ben's real account** (13 October 2026): `wren login`, `auth-status`, streamed replies, a second turn, a tool call's namespace round trip, `/model`, Escape, the sandbox refusing `~/.wren/auth`, refreshing, and `wren logout` (revocation confirmed, then signing back in). It took one fix, D131: the live route's final event has an empty `output` (journal 10, Idea 10). Not tried live: declining the plan permission, and what `earliest_refresh_at` looks like (Wren acts on it only if it's a number; refreshing worked either way). The fakes are built from OpenAI's docs, and the first real run proved they can be wrong: when something breaks, probe the live shape (event and item types only, never tokens or text) before changing code. Journal 10's known limits are issues #22 to #28; the CodeQL alerts #1 and #2 (an env var's *name* printed, matched by CodeQL on `API_KEYS`) were dismissed as false positives at his request.

**First thing next session: ask Ben how the OpenAI provider behaved with a real key.** It is tested only against a stand-in client built from the SDK's types (journal 08). Likely trouble spots, in order: replaying reasoning items between tool calls (`store: False`), an `/effort` level the model rejects, and the model-list filter. Fix what he finds first.

Confirmed by Ben against the real Anthropic API: `/usage`, `/compact`, `/history`, the model picker, and effort (a controlled low-versus-high comparison). Still unconfirmed there: tool loops with reasoning blocks (D45), cache reads showing in `/usage`, and resuming after a model switch.

**Step 11, extensions, is three separate pieces**, each its own commit and journal entry. **MCP is done** (journal 11, D137–D147, Ben's calls: stdio only, the official SDK on an anyio blocking portal, `~/.wren/mcp.json` personal only, every call asks with "always" per tool). The tests use a demo server built with the SDK (`tests/mcp_demo_server.py`). **Tried with a real server and a real model** (25 November 2026, journal 11, "Tried for real"): the reference filesystem server 2.4.0 with Claude Opus 5.5. Start-up, `/mcp`, declining, and approved create, write, edit and read calls all worked, and the `wren_reason` sentences were accurate and good enough to approve by. Weak spots: they often name a file without its folder, and the "why" is often just "as requested". Still untried: "always" for an MCP tool, and an older (2025-11-25) server, since this one agreed the new protocol. Ben removed the config afterwards: it duplicates Wren's own file tools, and an unpinned `npx -y` fetches code at every start. Its known limits are in journal 11. Still to come:
- **Subagents** (a task handed to a fresh conversation). Questions: which tools a subagent gets, whether it can ask the user for permission, how its result returns, whether it may use a different (cheaper) model or provider, and whether they run in parallel (D34 again).
- **Hooks** (the user's commands run at set moments). Questions: which moments, whether a hook can block an action, and where they are configured (a settings file, which also reopens saved permission rules, D50).

Things Ben has decided that aren't obvious from the code:

- **No ACP / Toad.** An ACP mode was built and removed in step 4 (D33): he found driving Wren through another program confusing, and wants no second way in. Don't re-propose it before step 8, and only if he raises it.
- **He tests Claude with a paid API balance, not his Claude subscription.** Don't build Claude subscription (OAuth) login. ChatGPT plan sign-in is different: he asked for it (issue #19), and it exists (`auth/`, D118–D130). Who pays must never change by itself (D119): no fallback from the plan to an API key, ever.
- **He likes a full-screen, Claude Code-like feel:** input box at the bottom, conversation above, questions in place.
- **Wren is multi-provider (Claude and OpenAI), and he may want more.** Keep provider differences behind the `Provider` interface, and have front ends ask the provider what it offers; adding a provider should touch only `providers/`, `config.py` and `cli.py`. An "OpenAI-compatible" Chat Completions provider for other vendors was offered and deferred (D70).
- **He wants evidence, not assertion, in what Wren reports about itself.** He asked how to verify the model actually in use, then the same for effort. `/usage` labels each line with its source (reported by the provider, Wren's own record, or documentation with a date); keep to that, and never present a setting Wren sent as something the API confirmed (D64, D68).
- **Anything Wren asks him to approve must be understandable without reading code or shell** (D83): a plain-English account first, labelled as the model's, with the literal thing underneath. Apply this to any new tool that asks permission (MCP tools especially).
- **He likes how Claude Code and Codex CLI present things, and says so.** Slash commands open in a panel above the prompt and close with Escape (D80) because he asked for that. When adding UI, match that feel: reference output in the panel, events as notes in the transcript, questions in the transcript.
- **He prefers one obvious way to do a thing over copying Claude Code's flags:** he rejected `--continue` plus `--resume` as confusing and chose `--resume` alone, opening the same picker as `/resume` (D57). Offer the simpler interface first.

Carried over, for whenever they fit (see "Known limits" in journals 03 and 04):

- An async core (D34) if parallel tools or subagents need it; Escape can lag while waiting for the model's first words.
- Provider gaps: no custom base URL, text only (journal 08).
- Session gaps: no expiry and no off switch (D63), no names or search, one folder at a time.
- Memory gaps: loading a subfolder's `WREN.md` on demand, imports, auto memory (D49), saved permission rules (D50).
- Context gaps: trimming old tool results before resorting to a summary (D40), compacting inside a very long turn (D47), keeping recent messages verbatim (D42 explains why not), showing cost in money.
- App gaps: expanding cut-off diffs and output, queueing a message while Wren works, showing a tool request as it's written (needs a provider event).

- Saving "always allow" rules between sessions (D23 left this out on purpose).
- The sandbox is macOS only, and its known gaps are in journal 09: commands inherit API keys, reads are broad, memory files aren't protected. Follow-ups offered: strip keys from the environment, a Linux sandbox, a reviewer model for commands outside the sandbox. "Always allow `git`" outside the sandbox still covers every git subcommand (D28).
- **Worktrees get the same sandbox rules as the working directory** (Ben asked; D116): the sandbox protects `.git`, `.claude` and the rest in every folder, so a worktree's own are covered. As in the main checkout, `git add` and `git commit` in a worktree still need `outside_sandbox`: they write the main checkout's `.git`.
- Any new tool that changes things leaves `PermissionRequest.contained` false unless Wren itself can establish containment (ARCHITECTURE invariant 25). MCP tools in particular.
- The tool-writing conventions are in `docs/ARCHITECTURE.md` ("Anatomy of a tool"): a nested Pydantic `Input(ToolInput)`, `permission()` for anything that changes things, and tests that use a fake asker.
- A front-end feature must work in both front ends or be clearly optional: `tui.py` and `repl.py` implement the same contract (ARCHITECTURE.md, "the front-end contract"). Nothing Textual-specific goes in `agent.py`, `tools/` or `commands.py`.
- The history is append-only between compactions, and requests are always built the same way (ARCHITECTURE invariants 2 and 16). Don't edit or reorder earlier messages, the system prompt or the tool list mid-session: it breaks prompt caching and can invalidate the model's reasoning blocks. `ReasoningBlock.data` is opaque: only its provider reads it.
- Every message enters the history through `Agent._add` (invariant 20); never append to `agent.messages` directly, or the session file misses it. The session file format is a promise (journal 07, Idea 3): add new line types, don't change existing ones, and bump `FORMAT_VERSION` only for a change old code can't read.
- On macOS there is no `timeout` command. If a test run hangs, it is almost certainly a UI test whose worker thread is waiting: run `tests/test_tui.py` alone with `-o faulthandler_timeout=20`.
- The system prompt is fixed for a conversation (invariant 17): memory is read at the start and on `/clear` only. Memory files are untrusted text (D53): never let one grant a permission or change what the registry enforces.
- In `tui.py`, only the app thread touches widgets, and text from the model, files or commands is never passed as markup. UI tests wait on conditions (`until`), never fixed sleeps.

## Commands

```bash
uv sync                                # Wren plus the dev group, as locked (D165); uv, never pip
uv run pytest tests/test_tools.py      # the tests for what you changed (CI runs them all)
uv run pre-commit run --all-files      # lint, format and types, as CI does
gh pr checks                           # did CI pass on this branch's pull request?
uv run wren --provider fake         # the app, offline: ls / read / search / write / edit / run
uv run wren --provider fake --plain   # the plain REPL
uv run python -m evals --list          # the agent evals (a real run costs money: ask Ben first)
```
