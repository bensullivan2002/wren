"""Reports: turning results into lines a person can scan.

Two views. While a run is going, one line per trial, so a long run shows
progress. At the end, one line per case with its pass rate, and under it each
check that failed and in how many trials, so a flaky behaviour looks
different from a broken one.
"""

from __future__ import annotations

from collections import Counter
from decimal import Decimal

from evals.runner import Result


def trial_line(result: Result, trial: int) -> str:
    verdict = "PASS" if result.passed else "FAIL"
    return (
        f"  {result.case} #{trial}: {verdict} "
        f"({result.trace.steps} model calls, {result.seconds:.0f}s)"
    )


def detail(result: Result) -> str:
    lines = [f"    failed: {failure}" for failure in result.failures]
    if result.trace.error:
        lines.append(f"    error: {result.trace.error}")
    for call in result.trace.calls:
        note = " (declined)" if call.declined else ""
        lines.append(f"    tool: {call.name} {_short(call.input)}{note}")
    lines.append(f"    reply: {_short(result.trace.reply, 300)}")
    return "\n".join(lines)


def summary(results: list[Result]) -> str:
    by_case: dict[str, list[Result]] = {}
    for result in results:
        by_case.setdefault(result.case, []).append(result)

    width = max((len(name) for name in by_case), default=0)
    lines = []
    for name, runs in by_case.items():
        passed = sum(run.passed for run in runs)
        lines.append(f"{name:<{width}}  {passed}/{len(runs)}")
        failed = Counter(failure for run in runs for failure in run.failures)
        for failure, count in failed.most_common():
            lines.append(f"    {failure}  ({count} of {len(runs)})")

    clean = sum(run.passed for run in results)
    lines.append("")
    lines.append(f"{clean} of {len(results)} runs passed. {_spent(results)}")
    return "\n".join(lines)


def _spent(results: list[Result]) -> str:
    costs = [result.cost for result in results]
    if costs and all(cost is not None for cost in costs):
        total = sum((cost for cost in costs if cost is not None), Decimal(0))
        return f"Cost: ${total:.2f} (from the provider's published prices)."
    return "Cost: unknown for this model."


def _short(value: object, limit: int = 120) -> str:
    text = " ".join(str(value).split())
    return text if len(text) <= limit else text[: limit - 1] + "…"
