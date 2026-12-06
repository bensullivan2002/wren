"""End-to-end: run the real `wren` program with the fake model and typed input."""

import json
import os
import subprocess
import sys
import tempfile
from datetime import date
from pathlib import Path

import pytest

from wren.config import API_KEYS, DEFAULT_MODEL, Config
from wren.prompts import build_system_prompt
from wren.settings import UserDefaults
from wren.tools import sandbox

SRC = Path(__file__).resolve().parents[1] / "src"
EMPTY_HOME = Path(tempfile.mkdtemp(prefix="wren-test-home-"))

# Wren runs without your settings and without any provider's variables (its
# API key, and anything else its SDK reads), so a test gives the same result
# whatever is set in the shell you run pytest from. The prefixes come from
# API_KEYS ("ANTHROPIC_API_KEY" gives "ANTHROPIC_"), so a provider added
# later is covered without anyone remembering to add it here.
LEFT_OUT = (
    "WREN_",
    *sorted({variable.split("_")[0] + "_" for variable, _ in API_KEYS.values()}),
)


def wren(*args, stdin="", cwd=None, env_extra=None):
    env = {k: v for k, v in os.environ.items() if not k.startswith(LEFT_OUT)}
    # A home directory with nothing in it, so the tests never pick up the
    # developer's own ~/.wren/WREN.md.
    env.update(
        {
            "PYTHONPATH": str(SRC),
            "NO_COLOR": "1",
            "HOME": str(EMPTY_HOME),
            **(env_extra or {}),
        }
    )
    return subprocess.run(
        [sys.executable, "-m", "wren", *args],
        input=stdin,
        capture_output=True,
        text=True,
        env=env,
        cwd=cwd,
        timeout=30,
        check=False,  # the tests check the exit code themselves
    )


def test_chat_with_the_fake_model():
    result = wren("--provider", "fake", stdin="hello wren\n/history\n/quit\n")
    assert result.returncode == 0
    assert "You said: hello wren" in result.stdout
    assert "[1] user" in result.stdout and "[2] assistant" in result.stdout
    assert not set("▀▄█") & set(result.stdout)  # the TUI logo must not leak into pipes


def test_the_fake_model_drives_a_real_tool_call(tmp_path):
    (tmp_path / "hello.txt").write_text("first line\nsecond line\n")
    result = wren("--provider", "fake", stdin="read hello.txt\n", cwd=tmp_path)

    assert (
        "▸ Read hello.txt  → 2 lines" in result.stdout
    )  # said in words, not as a function call
    assert "The first line is:      1\tfirst line" in result.stdout
    assert "2 model calls" in result.stdout


def test_tool_errors_are_shown_and_the_conversation_carries_on(tmp_path):
    result = wren("--provider", "fake", stdin="read nope.txt\nhello\n", cwd=tmp_path)
    assert "✗ No such file: nope.txt" in result.stdout
    assert "You said: hello" in result.stdout


def test_an_edit_is_shown_as_a_diff_and_happens_once_approved(tmp_path):
    (tmp_path / "hello.txt").write_text("first line\nsecond line\n")
    result = wren(
        "--provider", "fake", stdin="edit hello.txt first => 1st\ny\n", cwd=tmp_path
    )

    assert "Edit hello.txt" in result.stdout
    assert "│ -first line" in result.stdout and "│ +1st line" in result.stdout
    assert (
        "Allow? [y]es / [n]o / [a]lways allow ordinary file edits this session"
        in result.stdout
    )
    assert "→ hello.txt +1 −1" in result.stdout
    assert (tmp_path / "hello.txt").read_text() == "1st line\nsecond line\n"


# In the sandbox a command isn't asked about (D117), and the fake model can't
# ask to leave it, so the question is only seen where there's no sandbox.
@pytest.mark.skipif(sandbox.available(), reason="sandboxed commands don't ask")
def test_a_declined_command_does_not_run(tmp_path):
    result = wren("--provider", "fake", stdin="run touch made.txt\nn\n", cwd=tmp_path)
    assert (
        "Run a shell command" in result.stdout and "│ touch made.txt" in result.stdout
    )
    assert "Wren says: Run the command you typed after 'run'." in result.stdout
    assert "That is Wren's description. What will actually run is:" in result.stdout
    assert "✗ declined" in result.stdout
    assert not (tmp_path / "made.txt").exists()


@pytest.mark.skipif(not sandbox.available(), reason="needs macOS's sandbox-exec")
def test_a_sandboxed_command_runs_without_a_question(tmp_path):
    result = wren("--provider", "fake", stdin="run touch made.txt\n", cwd=tmp_path)
    assert "Allow?" not in result.stdout and (tmp_path / "made.txt").exists()


def test_always_is_remembered_for_the_session_and_listed(tmp_path):
    stdin = "write a.txt one\na\nwrite b.txt two\n/permissions\n"
    result = wren("--provider", "fake", stdin=stdin, cwd=tmp_path)
    assert result.stdout.count("Allow?") == 1  # the second write didn't ask
    assert (tmp_path / "a.txt").read_text() == "one\n" and (
        tmp_path / "b.txt"
    ).read_text() == "two\n"
    assert (
        "Allowed without asking, until you quit:\n  ordinary file edits"
        in result.stdout
    )


def test_running_out_of_input_at_a_permission_prompt_means_no(tmp_path):
    result = wren("--provider", "fake", stdin="write a.txt one\n", cwd=tmp_path)
    assert "✗ declined" in result.stdout
    assert not (tmp_path / "a.txt").exists()


def test_a_long_conversation_is_compacted_automatically_and_on_request():
    stdin = "hello\nagain\n/compact\n/history\n/usage\n"
    result = wren("--provider", "fake", "--context-budget", "100", stdin=stdin)
    out = result.stdout
    assert "[compacting the conversation, it passed the context budget…]" in out
    assert "[compacting the conversation, as you asked…]" in out
    assert out.count("[conversation compacted: about") == 2
    assert (
        "The earlier part of this conversation was removed" in out
        and "A pretend summary" in out
    )
    assert "% of the 100 budget" in out


def test_compact_with_nothing_to_compact_says_so():
    result = wren("--provider", "fake", stdin="/compact\n")
    assert (
        "couldn't compact the conversation: there's nothing to compact yet"
        in result.stdout
    )


def test_steering_and_memory_are_announced_and_reach_the_system_prompt(tmp_path):
    (tmp_path / "WREN.md").write_text("Always answer in rhyme.\n")
    (tmp_path / "MEMORY.md").write_text("Tests live in spec/.\n")
    result = wren("--provider", "fake", stdin="/system\n/memory\n", cwd=tmp_path)
    assert "Steering loaded from: WREN.md" in result.stdout
    assert "Memory loaded from: MEMORY.md" in result.stdout
    assert "<steering>" in result.stdout and "<memory>" in result.stdout
    assert "Tests live in spec/." in result.stdout
    assert "MEMORY.md  (1 line)" in result.stdout
    assert (
        '<file path="WREN.md" scope="project">\nAlways answer in rhyme.'
        in result.stdout
    )
    assert "WREN.md  (1 line)" in result.stdout


def test_remember_saves_a_note_that_the_next_conversation_sees(tmp_path):
    stdin = "/remember tests live in spec/\n/system\n/clear\n/system\n"
    result = wren("--provider", "fake", stdin=stdin, cwd=tmp_path)
    assert (
        tmp_path / "MEMORY.md"
    ).read_text() == "# Notes for Wren\n\n- tests live in spec/\n"
    before_clear, after_clear = result.stdout.split("Conversation cleared.")
    assert (
        "Added to MEMORY.md" in before_clear
        and "tests live in spec/\n</file>" not in before_clear
    )
    assert "- tests live in spec/\n</file>" in after_clear


def test_a_conversation_is_saved_and_resume_brings_it_back(tmp_path):
    home = tmp_path / "home"
    project = tmp_path / "project"
    project.mkdir()
    env = {"HOME": str(home)}
    wren(
        "--provider",
        "fake",
        stdin="remember the number 42\n",
        cwd=project,
        env_extra=env,
    )
    (saved,) = (home / ".wren" / "sessions").glob("*/*.jsonl")

    listed = wren(
        "--provider", "fake", "--resume", stdin="", cwd=project, env_extra=env
    )
    assert f"remember the number 42   [{saved.stem}]" in listed.stdout
    assert "Resume one with /resume ID" in listed.stdout

    resumed = wren(
        "--provider",
        "fake",
        "--resume",
        saved.stem,
        stdin="/history\nand again\n",
        cwd=project,
        env_extra=env,
    )
    assert (
        f"Resumed {saved.stem}" in resumed.stdout
        and "You said: remember the number 42" in resumed.stdout
    )
    kinds = [json.loads(line)["type"] for line in saved.read_text().splitlines()]
    # Two turns, all in the one file. Each model call's cost is logged just before its reply.
    assert kinds == [
        "meta",
        "message",
        "spent",
        "message",
        "message",
        "spent",
        "message",
    ]

    missing = wren(
        "--provider", "fake", "--resume", "nope", stdin="", cwd=project, env_extra=env
    )
    assert (
        "Couldn't resume" in missing.stdout
        and "This is a new conversation" in missing.stdout
    )


def test_models_can_be_listed_and_switched_in_plain_mode():
    result = wren("--provider", "fake", stdin="/model\n/model demo-fast\n/model\n")
    assert (
        "demo  (in use)" in result.stdout and "Switch with /model NAME" in result.stdout
    )
    assert (
        "Now using demo-fast." in result.stdout
        and "demo-fast  (in use)" in result.stdout
    )


def test_effort_can_be_listed_and_set_in_plain_mode_and_from_the_command_line():
    result = wren(
        "--provider",
        "fake",
        "--effort",
        "low",
        stdin="/effort\n/effort high\n/model demo-fast\n/effort\n",
    )
    out = result.stdout
    assert "demo (low effort)" in out  # the banner
    assert "low  (in use)" in out and "Switch with /effort LEVEL" in out
    assert "default (which is medium for this model)" in out
    assert "Effort is now high." in out
    assert "demo-fast has no separate effort setting" in out


def test_providers_can_be_listed_and_a_keyless_one_is_refused_in_plain_mode():
    result = wren(
        "--provider", "fake", stdin="/provider\n/provider openai\n/provider fake\n"
    )
    out = result.stdout
    assert (
        "fake   (in use, with demo)" in out
        and "openai   (needs OPENAI_API_KEY to be set)" in out
    )
    assert "Switch with /provider NAME" in out
    assert (
        "openai needs an API key: set OPENAI_API_KEY" in out
        and "Already using fake." in out
    )


def test_tools_command_lists_and_shows_tools():
    result = wren("--provider", "fake", stdin="/tools\n/tools read_file\n")
    assert "list_files" in result.stdout and "search" in result.stdout
    assert '"input_schema": {' in result.stdout


def test_missing_api_key_gives_a_helpful_message():
    result = wren()  # defaults to the anthropic provider, with no key set
    assert result.returncode == 1
    assert "ANTHROPIC_API_KEY is not set" in result.stderr
    assert "--provider fake" in result.stderr


def test_each_provider_names_its_own_missing_key():
    result = wren("--provider", "openai")
    assert result.returncode == 1
    assert (
        "OPENAI_API_KEY is not set" in result.stderr
        and "--provider fake" in result.stderr
    )


@pytest.mark.parametrize("value", ["1", "true", "yes", "on", " TRUE "])
def test_auto_config_accepts_explicit_true_values(value):
    assert Config.load(env={"WREN_AUTO": value}).auto is True


@pytest.mark.parametrize("value", ["", "0", "false", "no", "off", " OFF "])
def test_auto_config_accepts_false_values(value):
    assert Config.load(env={"WREN_AUTO": value}).auto is False


def test_auto_config_precedence_and_validation(tmp_path):
    from wren.cli import parse_args

    assert parse_args([]).auto is None
    assert parse_args(["--auto"]).auto is True
    assert Config.load(env={}).auto is False
    assert Config.load(auto=True, env={"WREN_AUTO": "false"}).auto is True
    assert Config.load(auto=False, env={"WREN_AUTO": "true"}).auto is False
    assert Config.load(auto=True, env={"WREN_AUTO": "typo"}).auto is True
    with pytest.raises(ValueError, match="WREN_AUTO"):
        Config.load(env={"WREN_AUTO": "typo"})

    # A saved file cannot silently remove questions in a newly cloned project.
    settings = tmp_path / "settings.json"
    settings.write_text('{"auto": true}')
    assert Config.load(env={}, user=UserDefaults(settings)).auto is False


def test_invalid_auto_environment_reports_a_helpful_error():
    result = wren("--provider", "fake", env_extra={"WREN_AUTO": "typo"})
    assert result.returncode == 1
    assert "WREN_AUTO" in result.stderr and "1/true/yes/on" in result.stderr
    assert "Traceback" not in result.stderr


@pytest.mark.parametrize(
    ("args", "env"),
    [(["--auto"], {"WREN_AUTO": "false"}), ([], {"WREN_AUTO": "1"})],
)
def test_startup_auto_allows_ordinary_edits_but_still_asks_for_protected_files(
    tmp_path, args, env
):
    result = wren(
        "--provider",
        "fake",
        "--plain",
        *args,
        stdin="write ordinary.txt hello\nwrite .envrc protected\nn\n/auto\nwrite after.txt no\nn\n",
        cwd=tmp_path,
        env_extra=env,
    )
    assert result.returncode == 0
    assert "Auto mode is on: ordinary project file edits won't ask." in result.stdout
    assert ("No sandbox is available" in result.stdout) == (not sandbox.available())
    assert result.stdout.count("Allow?") == 2
    assert (tmp_path / "ordinary.txt").read_text() == "hello\n"
    assert not (tmp_path / ".envrc").exists()
    assert not (tmp_path / "after.txt").exists()

    # Neither the startup choice nor /auto becomes a saved default.
    again = wren("--provider", "fake", stdin="write next.txt no\nn\n", cwd=tmp_path)
    assert "Auto mode is on:" not in again.stdout
    assert "Allow?" in again.stdout and not (tmp_path / "next.txt").exists()


def test_auto_notice_keeps_resume_notice(tmp_path):
    result = wren("--provider", "fake", "--auto", "--resume", "missing", cwd=tmp_path)
    assert result.returncode == 0
    assert "Couldn't resume:" in result.stdout and "Auto mode is on:" in result.stdout


@pytest.mark.parametrize("has_sandbox", [False, True])
def test_auto_notice_and_permissions_are_ready_before_plain_front_end(
    tmp_path, monkeypatch, has_sandbox
):
    from wren import cli
    from wren.messages import history_problems
    from wren.tools.permissions import Decision
    from wren.tools.shell import Shell

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setattr(cli, "sandbox_available", lambda: has_sandbox)
    monkeypatch.setattr(sandbox, "available", lambda: has_sandbox)
    for key in list(os.environ):
        if key.startswith("WREN_"):
            monkeypatch.delenv(key)

    def check(repl):
        assert repl.agent.tools.permissions.auto is True
        assert "Auto mode is on:" in repl.notice
        assert ("No sandbox is available" in repl.notice) == (not has_sandbox)
        assert repl.agent.messages == []
        assert history_problems(repl.agent.messages) == []
        if not has_sandbox:
            asked = []

            def deny(request):
                asked.append(request)
                return Decision.DENY

            repl.agent.tools.permissions.ask = deny
            request = Shell().permission(
                Shell.Input(command="touch made.txt", description="Create a file."),
                repl.agent.tools.context,
            )
            assert request is not None
            assert repl.agent.tools.permissions.allows(request) is False
            assert len(asked) == 1

    monkeypatch.setattr(cli.Repl, "run", check)
    assert cli.main(["--provider", "fake", "--plain", "--auto"]) == 0


def test_config_precedence_flag_then_env_then_default():
    env = {"WREN_MODEL": "from-env", "WREN_MAX_STEPS": "7"}
    assert Config.load(model="from-flag", env=env).model == "from-flag"
    assert Config.load(env=env).model == "from-env"
    assert Config.load(env=env).max_steps == 7
    # No step limit unless one is asked for; 0 is a real value ("no limit") from a flag.
    assert Config.load(env={}).max_steps == 0
    assert Config.load(max_steps=0, env=env).max_steps == 0
    assert Config.load(env={}).model == DEFAULT_MODEL
    # The default model follows the provider: a Claude name means nothing to OpenAI.
    assert Config.load(provider="openai", env={}).model == "gpt-6.1-sol"
    assert (
        Config.load(env={"WREN_PROVIDER": "openai", "WREN_MODEL": "gpt-6-astra"}).model
        == "gpt-6-astra"
    )
    # 0 is a real value for the budget ("never compact"), from a flag or the environment.
    assert (
        Config.load(context_budget=0, env={"WREN_CONTEXT_BUDGET": "5"}).context_budget
        == 0
    )
    assert Config.load(env={"WREN_CONTEXT_BUDGET": "0"}).context_budget == 0
    assert Config.load(env={"WREN_CONTEXT_BUDGET": "90000"}).context_budget == 90_000
    # Unset: no cap, so the budget comes from the model's window (Agent.context_budget).
    assert Config.load(env={}).context_budget is None
    assert Config.load(env={"WREN_EFFORT": "low"}).effort == "low"
    assert Config.load(effort="high", env={"WREN_EFFORT": "low"}).effort == "high"


def test_wrens_own_defaults_are_opus_and_sol_at_xhigh():
    anthropic = Config.load(env={})
    assert (anthropic.provider, anthropic.model, anthropic.effort) == (
        "anthropic",
        "claude-opus-5-5",
        "xhigh",
    )
    openai = Config.load(provider="openai", env={})
    assert (openai.model, openai.effort) == ("gpt-6.1-sol", "xhigh")
    assert (
        Config.load(provider="fake", env={}).effort is None
    )  # the pretend model has no such default


def test_a_saved_default_beats_wrens_and_flags_and_env_beat_it(tmp_path):
    user = UserDefaults(tmp_path / "settings.json")
    user.save("anthropic", "claude-sonnet-5-5", "low")

    saved = Config.load(env={}, user=user)
    assert (saved.model, saved.effort) == ("claude-sonnet-5-5", "low")
    # Another provider has its own entry, and is untouched.
    assert Config.load(provider="openai", env={}, user=user).model == "gpt-6.1-sol"
    # Flag, then environment, then the saved default.
    assert (
        Config.load(model="m-flag", env={"WREN_MODEL": "m-env"}, user=user).model
        == "m-flag"
    )
    assert Config.load(env={"WREN_MODEL": "m-env"}, user=user).model == "m-env"
    assert (
        Config.load(effort="high", env={"WREN_EFFORT": "medium"}, user=user).effort
        == "high"
    )
    assert Config.load(env={"WREN_EFFORT": "medium"}, user=user).effort == "medium"


def test_a_saved_effort_goes_with_its_model_and_is_not_lent_to_another():
    # Starting on another model gives that model its own effort, because the
    # saved level may not exist there. Naming the default model changes nothing.
    assert Config.load(model="claude-sonnet-5-5", env={}).effort is None
    assert Config.load(model="claude-opus-5-5", env={}).effort == "xhigh"
    # An explicit effort still applies to whatever model was asked for.
    assert Config.load(model="claude-sonnet-5-5", effort="low", env={}).effort == "low"


def test_system_prompt_describes_the_environment():
    prompt = build_system_prompt(cwd=Path("/tmp/project"), today=date(2026, 10, 11))
    assert "Working directory: /tmp/project" in prompt
    assert "Today's date: 2026-10-11" in prompt
