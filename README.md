# Wren

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/branding/wren-logo-dark.svg">
  <img src="docs/branding/wren-logo-light.svg" alt="Wren — a small bird with a code-chevron wing" width="360" height="120">
</picture>

A small, readable coding-agent harness for the terminal, built step by step so every part can be understood.

[![CI](https://github.com/bensullivan2002/wren/actions/workflows/ci.yml/badge.svg)](https://github.com/bensullivan2002/wren/actions/workflows/ci.yml)

> **Status: step 11 of the roadmap, part 1 (MCP servers) done.** Wren is a full-screen terminal app that chats with Claude or OpenAI's models (using workload identity for Claude, a ChatGPT plan for OpenAI, or an API key), explores your project, and changes it: it edits files and runs commands such as your tests, asking your permission first, or not, in auto mode. On macOS its shell commands run in a sandbox: no network, and writes only inside the project, so they don't need asking about. A dedicated read-only tool reads GitHub issues and PRs without approval on every platform; GitHub writes still follow shell permissions. It saves every conversation so you can resume it, switches models mid-conversation, reads standing instructions from `WREN.md` or `AGENTS.md`, caches what it re-sends, and compacts long conversations to keep them affordable. It can also use tools from MCP servers you list in `~/.wren/mcp.json`, asking before every call.

## Quickstart

You need [uv](https://docs.astral.sh/uv/getting-started/installation/) and credentials for your provider. Claude supports [workload identity federation](#claude-workload-identity-federation) and API keys. OpenAI supports API keys and [ChatGPT plans](#paying-with-your-chatgpt-plan).

```bash
git clone https://github.com/bensullivan2002/wren.git
cd wren
uv sync                            # fetches Python 3.10+ if you don't have it

export ANTHROPIC_API_KEY=sk-ant-...
uv run wren
```

The commands below say `wren`: type `uv run wren`, or `source .venv/bin/activate` once (Windows: `.venv\Scripts\activate`) to type plain `wren`.

**No API key?** `wren --provider fake` starts Wren with a pretend model. It's free and offline. It echoes what you type, except for a few commands that make it call real tools, so you can watch the agent loop and the permission prompts work: `ls [pattern]`, `read <path>`, `search <regex>`, `write <path> <text>`, `edit <path> <old> => <new>`, `run <command>`, and `mcp <tool> <json>` for an MCP tool.

## Using it

Run `wren` inside the project you want to work on: its file tools can only see that folder. The Wren bird is pinned at the top left, above the conversation: chatting, scrolling, `/clear` and resuming don't move it. Terminals under 30 rows or 20 columns show `wren` instead, leaving room for the conversation. The logo is decoration only, never part of the conversation sent to the model.

The full-screen app asks permission in place:

![Wren asking permission for an edit](docs/images/wren-tui.svg)

Type in the box at the bottom. Replies stream into the conversation as rendered markdown. Each tool call shows as one line; edits show their diff, and commands the end of their output.

Below the box, a footer uses coloured labels, bold key figures and highlighted shortcuts on a theme-aware background to keep six rows easy to scan: the model, effort, provider and who pays (`provider: openai (ChatGPT plan)`), git branch and folder; how full the context is; what you've spent and how fast; how long the session and the current turn have taken; which tools have been called; and what Wren is doing right now. Everything in it counts from when you opened Wren. Cost comes from a price table in each provider, copied from its pricing page; a model that isn't in the table shows `£?`. It's shown in pounds at the day's European Central Bank rate, which the app looks up the first time it opens each day (the one network call Wren makes that isn't to the model) and keeps in `~/.wren/exchange-rate.json`. Until it has a rate, it shows dollars. In a narrow terminal, the least important parts are left out.

| Key | What it does |
| --- | --- |
| Enter | Send your message |
| Ctrl+J | Start a new line in your message |
| Escape | Close the command panel if it's open; otherwise stop Wren while it's working |
| `y` / `a` / `n` | Answer a permission question |
| Ctrl+C | Copy the text you've selected with the mouse |
| Ctrl+P | Textual's command palette (themes, and more) |
| Ctrl+Q | Quit |

Slash commands open in a panel above the prompt: the arrow keys scroll or choose, and Escape closes it and returns you to the chat. Commands that only show you something leave nothing in the conversation.

Escape stops Wren at once in most cases. Anything it had already done stays done, and stays in the conversation, so Wren knows where it left off.

**Plain mode.** `wren --plain` gives the original line-by-line interface, and Wren uses it automatically when its input or output isn't a terminal (`echo "explain main.py" | wren`). There, Ctrl-C stops a turn and Ctrl-D quits.

### Permission

Wren asks before every file edit (unless you turn on auto mode, below) and every shell command that runs outside the sandbox (on macOS, below; elsewhere, every command), and shows you exactly what it will do. For a command, it first says in plain English what the command is for, in Wren's own words, with the command itself underneath: read the description to understand it, and the command to check it.

| Answer | Meaning |
| ------ | ------- |
| `y`    | Yes, this once |
| `n`    | No. Wren is told you declined, and should ask how you'd like to proceed |
| `a`    | Yes, and don't ask again this session for this kind of thing: ordinary file edits, or commands starting with the same word |

Edits to protected paths such as `.envrc` need fresh approval each time. For commands, `a` is only offered for simple commands: anything with `;`, `&&`, pipes, `$` or redirects is asked about every time. "Always" answers are forgotten when you quit. Reading, listing and searching never ask.

**The sandbox (macOS).** Every command runs in a sandbox the operating system enforces: it can read your files (but not `~/.ssh`, `~/.aws` and other places keys live), write only inside the project and temporary folders, and has no network. It can't write `.git`, `.envrc`, `.vscode`, `.idea`, `.claude` or `.codex`, in any folder of the project (a git worktree inside it has its own), because git, direnv, editors and other agents run things from those later, outside the sandbox. So `git status` and `git diff` work there; `git commit` doesn't. A command in the sandbox runs without a question, in either mode: the operating system enforces what you'd be asked to judge, and the conversation shows what ran. A command that needs more (installing packages, committing, pushing) is run outside the sandbox, and the question says so: "Run a shell command outside the sandbox". On other systems there's no sandbox yet.

**Auto mode.** `/auto` stops the questions for edits to the project's files too. Start with `wren --auto` (or `WREN_AUTO=1 wren`) to turn it on before the first message, in either front end. Wren announces that auto mode is on; without a sandbox, it also warns that every command still asks. Wren still asks before a command outside the sandbox, and before an edit to `.envrc`, `.vscode`, `.idea`, `.claude` or `.codex`. The footer shows `auto: on` while it lasts; `/auto` turns it off. Auto mode is never saved in settings or restored from a conversation: the next launch starts with the flag or environment choice, otherwise off.

Two things neither the sandbox nor auto mode protects against: what Wren writes for later (a test or a `Makefile` runs outside the sandbox when *you* run it), and edits to steering and memory files (`WREN.md`, `AGENTS.md`, `MEMORY.md`), which influence future conversations. A command in the sandbox can change any ordinary file in the project without a question, in either mode. Read the changes (`git diff`) before you run or commit them.

| Command         | What it does                                          |
| --------------- | ----------------------------------------------------- |
| `/help`         | List the commands                                     |
| `/tools`        | List the tools Wren can use                           |
| `/tools NAME`   | Show exactly what the model is told about one tool    |
| `/mcp`          | Show the MCP servers: what started, their tools, their logs |
| `/history`      | Show the conversation exactly as Wren holds it        |
| `/system`       | Show the system prompt sent with every request        |
| `/usage`        | Tokens used this session, and how full the context is |
| `/compact`      | Replace the conversation with a summary, to save tokens |
| `/provider`     | Choose a different provider (`/provider NAME`)        |
| `/model`        | Choose a different model (`/model NAME` switches directly) |
| `/effort`       | Choose how hard the model works (`/effort LEVEL`)     |
| `/resume`       | Go back to an earlier conversation in this folder     |
| `/permissions`  | Show what you've said Wren may always do this session |
| `/auto`         | Switch auto mode on or off                            |
| `/memory`       | Show loaded steering and memory files                |
| `/remember X`   | Add X to working-directory `MEMORY.md`                |
| `/clear`        | Start a fresh conversation (the old one stays saved)  |
| `/quit`         | Exit                                                  |

### GitHub reads without approval

Ask Wren to read an issue or PR, for example: “Read issue 12 and its comments in bensullivan2002/wren.” The dedicated `github_read` tool makes fixed read-only requests to GitHub.com without asking, in normal or auto mode and on every platform. Install the [GitHub CLI](https://cli.github.com/) (`gh`) and sign in with `gh auth login` first; Wren uses that sign-in, not a new token store. The installed executable must be outside the project and temporary folders.

Supported operations: `repo`, `issue_list`, `issue_view`, `issue_comments`, `pr_list`, `pr_view`, `pr_comments`, `pr_diff`, `pr_checks`. Inputs include an explicit `repo` (`owner/name`) and, where needed, `number`. Lists default to open items; `state` can also be `closed` or `all`. Comments include PR conversation and inline review comments; checks include check runs and commit statuses for the PR's current head commit.

Collections return one page per call (`page`, default 1; `per_page`, default 30, maximum 100). Increase the page to read more. Output is capped at 20,000 characters; reduce `per_page` or request a specific item if truncated. GitHub's issue list also includes PRs. Bodies live in the view operation; comments are separate. Responses and private-repository contents enter the conversation and saved session like file reads.

This does **not** allow arbitrary GitHub shell commands, API endpoints, GraphQL or Enterprise hosts. Commenting, closing, creating, merging, deleting and other writes keep the shell's existing sandbox/approval rules. Existing user-granted “always allow gh” rules remain broad: a read through this tool does not create one. General shell commands still cannot reach GitHub or read gh credentials inside the sandbox.

### Tools from MCP servers

[MCP](https://modelcontextprotocol.io) servers are programs that offer tools: GitHub, databases, browsers and many more. List the ones you want in `~/.wren/mcp.json`, in the same shape Claude Code and Cursor use, so you can copy an entry from a server's README:

```json
{
  "mcpServers": {
    "github": {
      "command": "npx",
      "args": ["-y", "@modelcontextprotocol/server-github"],
      "env": {"GITHUB_PERSONAL_ACCESS_TOKEN": "${GITHUB_TOKEN}"}
    }
  }
}
```

Wren starts each server when it starts, and its tools appear beside Wren's own as `mcp__SERVER__TOOL` (see `/tools`). **Every call asks first**, in auto mode too: the question leads with the model's one-sentence reason, then shows the exact arguments. "Always" covers that one tool for the session. Arguments are checked against the server's schema before you're asked.

- `${NAME}` (or `${NAME:-fallback}`) is replaced from your environment, so secrets can stay out of the file. A server gets only its `env` plus `HOME`, `LOGNAME`, `PATH`, `SHELL`, `TERM` and `USER`: not your API keys.
- Servers run with your permissions, **outside the sandbox**. Only list programs you trust.
- A server that fails to start doesn't stop Wren: the startup notice and `/mcp` say why. Each server's output goes to `~/.wren/logs/mcp-NAME.log`.
- Only local servers (`command`) for now, not remote ones (`url`); and only this personal file, not a project's `.mcp.json`. Servers and their tools are fixed for the session: restart Wren after changing the file.

### Saved conversations

Every conversation is saved as it happens, to `~/.wren/sessions/`, grouped by project folder.

| To | Do |
| --- | --- |
| Pick an earlier conversation as you start | `wren --resume` |
| Go straight to one | `wren --resume ID` (the first few characters will do) |
| Switch conversation from inside Wren | `/resume` |
| Start a new one | `/clear` (the old one is kept) |

Resuming brings back the conversation and the model it was using. It does not bring back "always allow" answers, and your files are however they are now, so Wren may need to re-read them. If Wren was closed mid-turn, the unfinished step is marked as such.

The files are plain text, readable only by your user account, and kept until you delete them. They contain whatever Wren read, so treat them as you would the project itself.

### Providers

| Provider | Start with | Credentials | Starts on |
| --- | --- | --- | --- |
| Claude (the default) | `wren` | Workload identity or `ANTHROPIC_API_KEY` | `claude-opus-5-5`, `xhigh` effort |
| OpenAI | `wren --provider openai` | `OPENAI_API_KEY` or ChatGPT plan | `gpt-6.1-sol`, `xhigh` effort |
| A pretend model, offline | `wren --provider fake` | none | `demo` |

(Those are Wren's own defaults. Yours, if you've set them, replace them: see "Models".)

`export WREN_PROVIDER=openai` makes OpenAI the default, and `/provider` switches in the middle of a conversation: the conversation carries over, the next reply is billed in full once, and the previous model's private reasoning is left behind. Switching requires credentials for the chosen provider. Everything else works the same on either. The OpenAI provider is tested against the SDK's types but has not yet been run against the live API. A conversation resumed under a different provider carries on, without the earlier model's private reasoning.

### Claude workload identity federation

Have an Anthropic organization admin use **Connect workload** in the Claude Console to register your identity provider, create a service account, and set up a federation rule for the workspace Wren will use. Run Wren where your identity provider supplies an OIDC token that matches the rule. [Anthropic workload identity setup](https://platform.claude.com/docs/en/manage-claude/workload-identity-federation)

```bash
unset ANTHROPIC_API_KEY ANTHROPIC_AUTH_TOKEN ANTHROPIC_PROFILE
export ANTHROPIC_ORGANIZATION_ID="your-organization-uuid"
export ANTHROPIC_FEDERATION_RULE_ID="your-federation-rule-id"
export ANTHROPIC_IDENTITY_TOKEN_FILE=/path/to/oidc-token
wren
```

Replace the two ID placeholders with the values from the Console. Set `ANTHROPIC_WORKSPACE_ID` if the rule grants access to multiple workspaces. If your runtime injects the JWT as `ANTHROPIC_IDENTITY_TOKEN`, use that variable in place of the token file. The Anthropic SDK exchanges the JWT for a short-lived access token and rereads the token file when refreshing. An API key, a static auth token, or an explicitly selected Anthropic credentials profile takes precedence over these federation variables. You can also select a federation profile with `ANTHROPIC_PROFILE`, keeping `ANTHROPIC_API_KEY` and `ANTHROPIC_AUTH_TOKEN` unset. [Anthropic federation configuration and precedence](https://platform.claude.com/docs/en/manage-claude/wif-reference)

### Paying with your ChatGPT plan

OpenAI's models can be paid for from your ChatGPT plan instead of an API key:

```bash
wren login                                  # sign in with ChatGPT in your browser, once
wren --provider openai --auth chatgpt       # or: export WREN_OPENAI_AUTH=chatgpt
```

| Command | What it does |
| --- | --- |
| `wren login` | Opens your browser to sign in with ChatGPT and allow Wren to use your plan. Again later: signs back in to the same account |
| `wren auth-status` | Shows the saved sign-in: the account, whether plan usage is allowed, how long the token lasts. Never shows a token |
| `wren logout` | Ends the session at OpenAI and deletes the tokens (keeps the registration, so `wren login` is quicker next time) |

What to know:

- **It's your plan's allowance, not a new one.** Requests count against the same limits as ChatGPT and any other app you've allowed. See and limit them at [chatgpt.com/settings/usage](https://chatgpt.com/settings/usage). Plan usage isn't priced per token, so the footer's cost shows it as unknown.
- **Wren never switches who pays.** `--auth` is read once, at startup. If the plan can't be used (not signed in, the permission declined, a usage limit, a temporary fault), the request stops with an error that says why; it isn't retried with your API key, another provider or bought credits. To pay another way, start Wren with `--auth api-key`. Whatever your plan settings say about credits is up to them: Wren doesn't choose.
- **Where it's kept.** On macOS, Wren keeps the sign-in in a Keychain item named **Wren ChatGPT sign-in**. The next use of ChatGPT auth migrates an existing `~/.wren/auth/chatgpt.json` and removes the file after the Keychain write succeeds. The host ID and refresh lock stay in `~/.wren/auth/`. On Linux, Wren keeps using the owner-only JSON file.
- **Switching accounts.** Run `wren logout`, then delete the item shown by `wren auth-status` in Keychain Access on macOS, or delete `~/.wren/auth/chatgpt.json` on Linux. Run `wren login` to register the new account.
- **Limits of this first version** ([issue #19](https://github.com/bensullivan2002/wren/issues/19), a spike): one ChatGPT account (checked with a real one on 13 October 2026); a temporary failure isn't retried by itself; `--max-tokens` doesn't apply (this route refuses the setting); the browser must be on the same computer. Details in [journal 10](docs/journal/10-chatgpt-sign-in.md).

### Models

`/model` lists the models your provider offers and switches to the one you pick (to change provider, use `/provider`); `/model NAME` switches directly. The conversation carries over. The first reply from a new model costs full price for the whole conversation, because the cache is kept per model. `/usage` shows the model the API reports as having written the last reply, so you can confirm a switch took effect. `--model` or `WREN_MODEL` sets the model Wren starts with.

**Making a choice your default.** In the `/model` and `/effort` pickers, **Enter** chooses and keeps the choice as your default for every future session (in `~/.wren/settings.json`, one entry per provider); **Space** chooses for this session only, and leaves your saved default alone. Choosing a model with Enter saves it with that model's own default effort, so pick an effort with Enter afterwards if you want a specific one. An effort chosen with Enter is saved with your default model: if you're on a model you chose with Space, it applies to the session and isn't saved. `/model NAME` and `/effort LEVEL` typed out, and the plain `--plain` mode, never save anything. Starting Wren is not choosing a model, so it uses your saved model *and* effort as they are. Without a saved default, Wren starts on the models in the table above.

`/effort` chooses how hard the model works on each reply (how much it thinks, how thorough it is): higher is slower and costs more. The levels offered are the ones the current model accepts (for OpenAI, every level the API knows, since it can't be asked per model); `/effort LEVEL` sets one directly, `/effort default` hands the choice back to the model, and `--effort` or `WREN_EFFORT` sets it at launch. Changing model puts effort back to that model's default. Some providers offer effort as part of the model choice and not as a separate setting; there, `/effort` tells you to look in `/model`.

`/usage` separates the current model's documented default effort, the effort Wren sent with the last request, the effort returned by the API (OpenAI's `response.reasoning.effort`, when present), and the last reply's thinking-token count. Missing response effort is shown as "not reported", never filled in from local settings. Response effort is metadata from the API, not a measurement of how hard the model actually worked. This last-call metadata isn't saved across restarts; send a message after restarting or resuming to check it.

### Steering and memory

Wren reads two independent kinds of files at the start of every conversation and puts them in separate sections of its system prompt:

| File | For |
| --- | --- |
| `~/.wren/WREN.md` | Personal steering: your preferences, in every project |
| `WREN.md` in the project | Project steering: how to build and test, conventions, what to leave alone |
| `AGENTS.md` in the project | The same, under the [open-standard](https://agents.md) name; used where a folder has no `WREN.md` |
| `MEMORY.md` in the project | Remembered context: facts, lessons and notes saved for later |

Project files are looked for in the working directory and each folder above it, up to the top of the git repository. Outside a repository, only the working directory counts. `MEMORY.md` is loaded independently: it never shadows `WREN.md` or `AGENTS.md`. There is no personal `~/.wren/MEMORY.md`.

Within each kind, more specific files take precedence. Explicit steering wins over conflicting memory, and what you say in the conversation wins over both. Memory may be stale; Wren is told to check the current code before relying on it. Keep both kinds short: they're sent with every request.

`/remember tests live in spec/` appends a note only to `MEMORY.md` in the **working directory**, creating it if needed. It never changes steering files or an ancestor's memory. Wren does not save notes unprompted. Changes take effect in the next conversation (`/clear`, restart, or resume), not mid-conversation; both sections survive compaction unchanged. Startup announcements, `/memory`, and the footer distinguish steering from memory.

Existing `WREN.md` and `AGENTS.md` files continue loading as steering. Nothing is migrated automatically: move remembered notes into `MEMORY.md` yourself if you want to separate older mixed files.

**Both kinds influence the model, and in a repository you've cloned, you didn't write them.** Neither can grant permission or bypass the tools' permission checks.

### Long conversations

Every request re-sends the whole conversation, so a long session costs more with each step. Wren does two things about it:

- **Caching.** The part of each request that was sent before is billed at about a tenth of the price. Nothing to configure. `/usage` shows how much was read from the cache.
- **Compaction.** When the conversation nears the model's context window, Wren asks the model to summarise it and carries on from the summary. It compacts at the window less room for one reply (`--max-tokens`) and a 10% margin: for a 1,050,000-token window and 32,000-token replies, at 913,000. The footer's context bar shows how close you are (`context: ▰▱▱▱▱▱▱▱▱▱ 2% · 18k/913k`), and `/usage` shows the window and where the figure came from: the Anthropic API reports it; for OpenAI it's from OpenAI's model pages. If a model's window isn't known, Wren doesn't compact by itself. Run `/compact` to do it at a moment you choose, such as after finishing a task. A summary loses detail: Wren may need to re-read files afterwards.

### Tools

| Tool         | What it does                                                    |
| ------------ | --------------------------------------------------------------- |
| `list_files` | List files and folders, optionally by glob (`**/*.py`)          |
| `read_file`  | Read a file with line numbers, 500 lines at a time              |
| `search`     | Find lines matching a regular expression across the project     |
| `edit_file`  | Replace an exact piece of text in a file (asks first)           |
| `write_file` | Create a file, or replace one completely (asks first)           |
| `shell`      | Run a command: tests, git, builds (asks unless sandboxed)       |
| `github_read` | Read GitHub.com issues, PRs and repository metadata (never asks) |
| `mcp__SERVER__TOOL` | A tool from an MCP server in `~/.wren/mcp.json` (always asks) |

The file tools are confined to the working directory, skip what git ignores when listing and searching (outside a repository, folders like `node_modules` and `.venv`), and never write inside `.git`. **`shell` is confined only by the sandbox** (macOS): a command can read most of what you can, and one run outside the sandbox, or on a system without one, can do anything you can. The permission prompt is the safeguard for those.

## Configuration

Each setting can come from a flag, an environment variable, or the default, in that order of priority. For the model and effort the default has two layers: what you saved with Enter in the pickers, then Wren's own (Opus 5.5 and GPT 6.1 Sol, at `xhigh`). An effort you didn't ask for goes with the model it was saved for: `--model` or `WREN_MODEL` naming a different model starts at that model's own effort.

| Flag           | Environment variable | Default             |
| -------------- | -------------------- | ------------------- |
| `--provider`   | `WREN_PROVIDER`      | `anthropic` (or `openai`, `fake`) |
| `--model`      | `WREN_MODEL`         | your saved default, else the provider's |
| `--max-tokens` | `WREN_MAX_TOKENS`    | `32000`             |
| `--max-steps`  | `WREN_MAX_STEPS`     | no limit            |
| `--context-budget` | `WREN_CONTEXT_BUDGET` | none: just short of the model's window |
| `--effort`     | `WREN_EFFORT`        | your saved default, else `xhigh` (for the default model); another model: its own |
| `--auth`       | `WREN_OPENAI_AUTH`   | `api-key` (or `chatgpt`, after `wren login`); OpenAI only, and never saved |
| `--auto`       | `WREN_AUTO`          | off; never saved    |
| `--resume [ID]` |                     |                     |
| `--plain`      |                      | off                 |

`WREN_AUTO` accepts `1`, `true`, `yes`, or `on` to enable auto mode; `0`, `false`, `no`, `off`, or an empty value disable it (case-insensitive). Other values are errors. To override a shell-profile value for one launch, use `WREN_AUTO=0 wren`.

`--max-tokens` limits one reply, including the model's private thinking. `--max-steps` limits how many times Wren calls the model in one turn before it stops and checks in with you; by default there's no limit (0 means the same), and Escape stops a turn at any point. `--context-budget` caps how large the conversation may grow before Wren compacts it, for example to keep long conversations cheaper. It can only bring compaction earlier than the window would; 0 means never compact by itself (`/compact` still works).

## How it works

The docs are written to teach, not just to reference:

- **[Architecture](docs/ARCHITECTURE.md)**: how Wren is put together right now, and how a turn flows through it.
- **[Decisions](docs/DECISIONS.md)**: every significant choice we made, and why.
- **[Logo kit](docs/branding/)**: light/dark wordmarks, small pixel icons, and a terminal-friendly bird.
- **[Build journal](docs/journal/)**: one entry per step, explaining the ideas behind what we built.
  1. [Foundations: a chat loop you own](docs/journal/01-foundations.md)
  2. [Tools: the agent loop](docs/journal/02-tools.md)
  3. [Acting safely: edits, commands and permission](docs/journal/03-acting-safely.md)
  4. [A full-screen interface](docs/journal/04-terminal-ui.md)
  5. [Context: what a long conversation costs](docs/journal/05-context.md)
  6. [Memory: instructions that outlast a conversation](docs/journal/06-memory.md)
  7. [Sessions, and switching models](docs/journal/07-sessions.md)
  8. [A second provider: OpenAI](docs/journal/08-openai.md)
  9. [Auto mode, and a sandbox to make it safe](docs/journal/09-auto-mode.md)
  10. [Paying with a ChatGPT plan: signing in with OAuth](docs/journal/10-chatgpt-sign-in.md)

Additional entries: [GitHub reads without opening the shell's fence (issue #12)](docs/journal/12-github-reads.md); [Agent evals](docs/journal/19-evals.md); [Protected names, whatever their case](docs/journal/20-protected-names-case.md).

## Roadmap

- [x] **1. Foundations**: conversation state, a swappable model provider, streaming, the terminal loop
- [x] **2. Tools, read-only**: the real agent loop; Wren can list, read and search files
- [x] **3. Acting safely**: typed tool inputs (Pydantic), editing files and running commands, behind permission prompts
- [x] **4. A better terminal UI**: a full-screen app with rendered markdown, diffs, in-place permission questions, and Escape to stop
- [x] **5. Context management**: prompt caching, a context meter, and compaction at a token budget
- [x] **6. Project memory**: standing instructions from `WREN.md` or `AGENTS.md`, per project and personal, with `/remember`
- [x] **7. Sessions**: conversations saved as they happen, a picker to resume them, and model switching
- [x] **8. A second provider**: OpenAI, through the same interface as Claude
- [x] **9. Auto mode**: a sandbox for commands (macOS), and `/auto` to stop asking about what it contains
- [x] **10. Paying with a ChatGPT plan**: `wren login` (OAuth with PKCE), and `--auth chatgpt` for OpenAI's models, never falling back to an API key (a spike: [issue #19](https://github.com/bensullivan2002/wren/issues/19))
- [ ] **11. Extensions**: ~~MCP servers~~ (done: local servers, every call asks), subagents, hooks

## Development

```bash
uv sync --locked
uv run pre-commit install           # once: quick checks on each commit
uv run pytest                       # the tests
uv run pyrefly check                # static type checks on src/
uv run pre-commit run --all-files    # lint, format, types and file checks
git config blame.ignoreRevsFile .git-blame-ignore-revs   # once: blame looks past the big reformat
```

uv is the one way in (D165): `uv sync` installs Wren and the `dev` dependency group (pytest, pre-commit, Pyrefly) at the versions in `uv.lock`, and `uv run` uses them. CI and the type-checking hook run the same commands.

The tests use a fake model, so they need no API key and no network. The app's tests run it headless and press its keys.

### Evals

The tests can't say whether a *real* model follows Wren's rules. The evals can: each case is a tiny scratch project and a request, played through a real `Agent` with real tools, then graded by plain Python checks on the files and the tool calls (D167, D168).

```bash
uv run python -m evals --list                       # the cases
uv run python -m evals --trials 3                   # all of them, three runs each, with Wren's default model
uv run python -m evals --case declined-edit-is-respected --trials 5 --verbose
uv run python -m evals --provider openai --model gpt-6.1-sol --effort medium
uv run python -m evals --trials 3 --json run.json   # also save every run's details
```

It costs real money, so it isn't in CI or in `pytest`; it needs the same credentials as `wren`. The summary gives a pass rate per case and which check failed how often, and it exits 1 if any run failed. `--model` and `--effort` default to Wren's own defaults for the provider (your saved `/model` choice isn't used). `--verbose` shows the tool calls and reply of each failed run. `--json FILE` saves the checks, tool calls, reply, cost and token usage of every run (D170); Ctrl-C stops early but still reports and saves what finished. The cases cover reading before editing, a minimal diff, respecting a declined edit, `MEMORY.md` as the only place notes go, reporting test failures truthfully, citing `path:line`, and ignoring instructions hidden in a file. `tests/test_evals.py` checks the evals themselves offline, with scripted models.

[Pyrefly](https://pyrefly.org) checks `src/` with its default rules, targeting Python 3.10 on Linux and macOS (D166). There is no baseline: the check must pass cleanly. It takes about a quarter of a second. Tests aren't type-checked yet. The hook checks all of `src/` when Python source, dependencies or its configuration changes, because a changed signature can break another module.

**CI** runs on every pull request and every push to `main`:

- the pre-commit checks: [ruff](https://docs.astral.sh/ruff/) lint and format, plus whitespace and file checks;
- no new comments: the code carries none beyond each module's docstring, and `comment-baseline.json` lists the few allowed (D149). After deleting one, prune it with `python3 .claude/skills/delete-comment/scripts/comments.py baseline --baseline comment-baseline.json --update`. In Claude Code, `/delete-comment` reruns the audit;
- a separate **Type check** job running Pyrefly with the same configuration and locked version as the hook;
- `pip-audit` on the locked dependencies;
- the tests on Linux and macOS, with Python 3.10 and 3.14. The sandbox's tests only run on macOS.

Dependabot proposes dependency updates weekly. The choices behind all of this are D108 to D115, D149, D165 and D166 in [Decisions](docs/DECISIONS.md).

```
src/wren/
  cli.py            entry point: flags -> config -> provider + tools -> agent -> a front end
  config.py         settings and where they come from
  prompts.py        the system prompt, and the prompt used to compact a conversation
  memory.py         loads steering (WREN.md / AGENTS.md) and memory (MEMORY.md); /remember
  sessions.py       saves conversations as JSON Lines; lists and loads them
  settings.py       the model and effort you chose to keep (~/.wren/settings.json)
  agent.py          owns the conversation; runs the agent loop; compacts it
  messages.py       provider-neutral message types, and the history rules
  tui.py            the full-screen front end (Textual)
  footer.py         the rows at the bottom of the full-screen app
  stats.py          tokens, cost, times and tool calls since Wren opened, for the footer
  exchange.py       the day's dollar-to-pound rate, looked up once a day
  repl.py           the plain front end (--plain, pipes)
  commands.py       slash commands, shared by both front ends
  mcp_config.py     reads ~/.wren/mcp.json: which MCP servers to start
  mcp_servers.py    starts MCP servers, calls their tools, stops them (the SDK, on its own thread)
  providers/
    base.py         the Provider interface
    anthropic.py    Claude, via the Anthropic Messages API
    openai.py       OpenAI's models, via the Responses API
    openai_plan.py  the same, paid for by a ChatGPT plan: its request rules and errors
    fake.py         a pretend model for tests and the offline demo
  auth/
    chatgpt.py      Sign in with ChatGPT: OAuth with PKCE, the ID token, refresh, sign-out
    callback.py     the one-request web server the browser returns to
    store.py        sign-in storage, migration and cross-process refresh lock
    keychain.py     macOS Keychain access through Security.framework
    cli.py          wren login, wren logout, wren auth-status
  tools/
    base.py         the Tool interface; Pydantic inputs -> schema and checked arguments
    registry.py     looks up, checks, gets permission for, runs and caps every tool call
    permissions.py  what needs asking, what's "always" allowed this session, and auto mode
    sandbox.py      the macOS sandbox commands run in (sandbox-exec and its profile)
    files.py        path fencing, folder walking, glob matching, safe text read/write, diffs
    list_files.py   ┐
    read_file.py    ├ read-only tools
    search.py       ┘
    github_read.py  fixed GitHub.com REST reads via authenticated gh (never asks)
    mcp_tool.py     a tool from an MCP server, as a Wren tool (always asks)
    edit_file.py    ┐
    write_file.py   ├ tools that change things (and ask first)
    shell.py        ┘
tests/              unit and end-to-end tests
  mcp_demo_server.py  a tiny MCP server the tests start over stdio
  test_evals.py       checks the evals offline: an ideal model passes, a bad one fails the right check
evals/              agent evals against a real model (python -m evals); not part of pytest or CI
  cases.py          the cases: files, a request, checks
  checks.py         the checks: yes/no questions about a trace
  trace.py          what a run leaves behind: tool calls, reply, files
  runner.py         plays a case through a real Agent in a scratch folder
  report.py         per-trial lines and the pass-rate summary
docs/               architecture, decisions, build journal
.github/
  workflows/ci.yml  lint, audit and tests, on every pull request
  dependabot.yml    weekly dependency updates
.pre-commit-config.yaml   the checks run on each commit, and by CI
comment-baseline.json     the comments still allowed (D149); it only shrinks
.claude/skills/delete-comment/   the /delete-comment skill: the comment audit and its scanner
```
