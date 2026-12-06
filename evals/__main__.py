"""The command line: `uv run python -m evals`.

    uv run python -m evals                          every case, once, with Wren's default model
    uv run python -m evals --trials 5               five runs of each, for a pass rate
    uv run python -m evals --case fix-failing-test  just one (repeatable)
    uv run python -m evals --provider openai --model gpt-6.1-sol
    uv run python -m evals --trials 3 --json run.json    also save every run's details
    uv run python -m evals --list

Real models cost money, so nothing here runs in CI or under pytest. Exits 1
if any run failed, so a script can tell. Ctrl-C stops early but still reports
(and saves) the runs that finished.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence
from datetime import datetime, timezone
from pathlib import Path

from evals import report
from evals.cases import CASES, find
from evals.runner import Result, run_case
from wren.config import DEFAULT_PROVIDER, default_choice
from wren.providers import PROVIDERS, make_provider


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m evals", description="Run Wren's agent evals."
    )
    parser.add_argument("--provider", choices=PROVIDERS, default=DEFAULT_PROVIDER)
    parser.add_argument("--model", help="default: Wren's default for the provider")
    parser.add_argument("--effort", help="default: Wren's default for the model")
    parser.add_argument(
        "--case", action="append", default=[], help="run only this case (repeatable)"
    )
    parser.add_argument("--trials", type=int, default=1, help="runs of each case")
    parser.add_argument("--list", action="store_true", help="list the cases and stop")
    parser.add_argument(
        "--verbose",
        action="store_true",
        help="show the tool calls and reply of every failed run",
    )
    parser.add_argument(
        "--json",
        type=Path,
        metavar="FILE",
        help="also write every run's checks, tool calls, reply and cost to FILE",
    )
    args = parser.parse_args(argv)

    if args.list:
        for case in CASES:
            print(f"{case.name}: {case.prompt}")
        return 0
    if args.trials < 1:
        parser.error("--trials must be at least 1")
    try:
        cases = find(args.case) if args.case else list(CASES)
    except ValueError as e:
        parser.error(str(e))
    if args.json is not None and (args.json.is_dir() or not args.json.parent.is_dir()):
        parser.error(f"can't write {args.json}: its folder doesn't exist")

    default_model, default_effort = default_choice(args.provider)
    model = args.model or default_model
    effort = args.effort or default_effort

    print(f"Provider {args.provider}, model {model}, effort {effort or 'default'}.")
    started = datetime.now(timezone.utc)
    results: list[Result] = []
    interrupted = False
    try:
        for case in cases:
            for trial in range(1, args.trials + 1):
                try:
                    provider = make_provider(args.provider, model, effort)
                except Exception as e:  # noqa: BLE001 - any setup failure is reported once, plainly
                    print(f"evals: {e}", file=sys.stderr)
                    return 2
                result = run_case(case, provider, trial)
                results.append(result)
                print(report.trial_line(result, trial), flush=True)
                if args.verbose and not result.passed:
                    print(report.detail(result), flush=True)
    except KeyboardInterrupt:
        interrupted = True
        print("\nInterrupted: reporting the runs that finished.")

    print()
    print(report.summary(results))
    if args.json is not None and results:
        document = report.document(args.provider, model, effort, started, results)
        args.json.write_text(json.dumps(document, indent=2) + "\n", encoding="utf-8")
        print(f"Details saved to {args.json}.")
    if interrupted:
        return 130
    return 0 if all(result.passed for result in results) else 1


if __name__ == "__main__":
    sys.exit(main())
