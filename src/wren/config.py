"""Settings, and where they come from.

Each setting is looked up in layers, and the first layer that has a value wins:

    1. a command-line flag     wren --model claude-opus-5-5
    2. an environment variable WREN_MODEL=claude-opus-5-5 wren
    3. your saved default      chosen with Enter in the /model or /effort picker
    4. Wren's own default      below
    5. the model's own default (for effort: nothing is sent)

Flags win because they're the most specific ("just this run"); environment
variables are good for "always, on this machine" (put them in your shell
profile); your saved default (settings.py) is what you last chose to keep.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass

from wren.settings import UserDefaults

DEFAULT_PROVIDER = "anthropic"
DEFAULT_MODELS = {
    "anthropic": "claude-opus-5-5",
    "openai": "gpt-6.1-sol",
    "fake": "demo",
}
DEFAULT_EFFORTS: dict[str, str | None] = {
    "anthropic": "xhigh",
    "openai": "xhigh",
    "fake": None,
}
DEFAULT_MODEL = DEFAULT_MODELS[DEFAULT_PROVIDER]


def default_choice(
    provider: str, user: UserDefaults | None = None
) -> tuple[str, str | None]:
    saved = user.get(provider) if user is not None else None
    if saved is not None:
        return saved
    return DEFAULT_MODELS.get(provider, DEFAULT_MODEL), DEFAULT_EFFORTS.get(provider)


API_KEYS = {
    "anthropic": ("ANTHROPIC_API_KEY", "the Claude Console"),
    "openai": ("OPENAI_API_KEY", "the OpenAI platform dashboard"),
}

API_KEY = "api-key"
CHATGPT = "chatgpt"
AUTH_ROUTES = (API_KEY, CHATGPT)

DEFAULT_MAX_TOKENS = 32_000
DEFAULT_MAX_STEPS = 0
COMPACTION_MARGIN = 0.10


@dataclass
class Config:
    provider: str = DEFAULT_PROVIDER
    model: str = DEFAULT_MODEL
    max_tokens: int = DEFAULT_MAX_TOKENS
    max_steps: int = DEFAULT_MAX_STEPS
    context_budget: int | None = None
    effort: str | None = None
    auth: str = API_KEY
    auto: bool = False

    @classmethod
    def load(
        cls,
        *,
        provider: str | None = None,
        model: str | None = None,
        max_tokens: int | None = None,
        max_steps: int | None = None,
        context_budget: int | None = None,
        effort: str | None = None,
        auth: str | None = None,
        auto: bool | None = None,
        env: Mapping[str, str] = os.environ,
        user: UserDefaults | None = None,
    ) -> Config:
        if auto is None:
            value = env.get("WREN_AUTO", "").strip().lower()
            if value not in ("", "0", "false", "no", "off", "1", "true", "yes", "on"):
                raise ValueError(
                    f"WREN_AUTO is {env['WREN_AUTO']!r}: use 1/true/yes/on or 0/false/no/off"
                )
            auto = value in ("1", "true", "yes", "on")
        provider = provider or env.get("WREN_PROVIDER") or DEFAULT_PROVIDER
        auth = auth or env.get("WREN_OPENAI_AUTH") or API_KEY
        if auth not in AUTH_ROUTES:
            raise ValueError(
                f"WREN_OPENAI_AUTH is {auth!r}: it should be one of {', '.join(AUTH_ROUTES)}"
            )
        default_model, default_effort = default_choice(provider, user)
        model = model or env.get("WREN_MODEL") or default_model
        effort = (
            effort
            or env.get("WREN_EFFORT")
            or (default_effort if model == default_model else None)
        )
        return cls(
            provider=provider,
            model=model,
            max_tokens=max_tokens
            or int(env.get("WREN_MAX_TOKENS") or DEFAULT_MAX_TOKENS),
            # D152: `is not None`, not `or`, here and for the budget: 0 is a real choice.
            max_steps=(
                max_steps
                if max_steps is not None
                else int(env.get("WREN_MAX_STEPS") or DEFAULT_MAX_STEPS)
            ),
            effort=effort,
            auth=auth,
            auto=auto,
            context_budget=(
                context_budget
                if context_budget is not None
                else (
                    int(env["WREN_CONTEXT_BUDGET"])
                    if env.get("WREN_CONTEXT_BUDGET")
                    else None
                )
            ),
        )
