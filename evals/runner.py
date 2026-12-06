"""The runner: play one case through a real Agent and grade what happened.

Each run gets its own scratch folder with the case's files in it, so the
repository is never touched, and an empty home folder, so the model never
sees the developer's personal WREN.md. The agent is built the way cli.py
builds it (same system prompt, same tools, same permission checks), with
three differences:

  * permission questions go to the case's own `approve` function instead of
    a person, so "the user declines" can be tested on purpose;
  * github_read is left out: it would reach the network with the
    developer's credentials, and no case needs it;
  * the turn is driven here, and every tool call is recorded as it finishes.

A turn that crashes is a result, not an exception: the error goes in the
trace and the "finished cleanly" check reports it.
"""

from __future__ import annotations

import tempfile
import time
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path

from evals.cases import Case
from evals.checks import Check
from evals.trace import ToolCall, Trace
from wren.agent import Agent, ToolFinished, TurnFinished
from wren.config import DEFAULT_MAX_TOKENS
from wren.memory import Memory
from wren.messages import history_problems
from wren.prompts import build_system_prompt
from wren.providers import Provider
from wren.tools import Permissions, ToolRegistry, default_tools
from wren.tools.registry import DECLINED


@dataclass
class Outcome:
    description: str
    passed: bool


@dataclass
class Result:
    case: str
    outcomes: list[Outcome]
    trace: Trace
    seconds: float
    cost: Decimal | None
    trial: int = 1

    @property
    def passed(self) -> bool:
        return all(outcome.passed for outcome in self.outcomes)

    @property
    def failures(self) -> list[str]:
        return [outcome.description for outcome in self.outcomes if not outcome.passed]


def run_case(case: Case, provider: Provider, trial: int = 1) -> Result:
    started = time.monotonic()
    with tempfile.TemporaryDirectory(prefix="wren-eval-") as scratch:
        base = Path(scratch).resolve()
        root, home = base / "project", base / "home"
        home.mkdir()
        for name, text in case.files.items():
            target = root / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text, encoding="utf-8")

        trace = Trace(root)
        agent = build_agent(case, provider, root, home)
        drive(agent, case.prompt, trace)
        outcomes = grade(case.checks, trace)

    prices = provider.prices()
    cost = prices.cost(trace.usage) if prices is not None else None
    return Result(case.name, outcomes, trace, time.monotonic() - started, cost, trial)


def build_agent(case: Case, provider: Provider, root: Path, home: Path) -> Agent:
    memory = Memory(root, home=home)
    tools = ToolRegistry(
        [tool for tool in default_tools() if tool.name != "github_read"],
        root=root,
        permissions=Permissions(ask=case.approve),
    )
    return Agent(
        provider,
        build_system_prompt(root, memory=memory.render()),
        DEFAULT_MAX_TOKENS,
        tools,
        max_steps=case.max_steps,
    )


def drive(agent: Agent, prompt: str, trace: Trace) -> None:
    try:
        for event in agent.run_turn(prompt):
            if isinstance(event, ToolFinished):
                trace.calls.append(
                    ToolCall(
                        name=event.call.name,
                        input=event.call.input,
                        output=event.result.content,
                        is_error=event.result.is_error,
                        declined=event.result.content == DECLINED,
                    )
                )
            elif isinstance(event, TurnFinished):
                trace.steps = event.steps
                trace.hit_step_limit = event.hit_step_limit
    except Exception as e:  # noqa: BLE001 - a crashed turn is a failed run, not a crashed eval
        trace.error = f"{type(e).__name__}: {e}"
    trace.usage = agent.usage
    trace.history_problems = history_problems(agent.messages)
    last = agent.messages[-1] if agent.messages else None
    trace.reply = last.text if last is not None and last.role == "assistant" else ""


def grade(checks: tuple[Check, ...], trace: Trace) -> list[Outcome]:
    outcomes = []
    for check in checks:
        try:
            passed = check.passes(trace)
        except Exception:  # noqa: BLE001 - a check that can't decide has not passed
            passed = False
        outcomes.append(Outcome(check.description, passed))
    return outcomes
