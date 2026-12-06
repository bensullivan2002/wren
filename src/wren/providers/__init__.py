"""Model providers, and a factory that picks one by name."""

from __future__ import annotations

from wren.config import API_KEY, CHATGPT
from wren.providers.base import Provider

PROVIDERS = ("anthropic", "openai", "fake")


def make_provider(
    name: str, model: str, effort: str | None = None, auth: str = API_KEY
) -> Provider:
    if name == "anthropic":
        from wren.providers.anthropic import AnthropicProvider

        return AnthropicProvider(model, effort=effort)
    if name == "openai":
        from wren.providers.openai import OpenAIProvider

        if auth == CHATGPT:
            from wren.auth.chatgpt import ChatGPTSession

            plan = ChatGPTSession()
            plan.check()
            return OpenAIProvider(model, effort=effort, plan=plan)
        return OpenAIProvider(model, effort=effort)
    if name == "fake":
        from wren.providers.fake import FakeProvider

        return FakeProvider(delay=0.03, effort=effort)
    raise ValueError(f"unknown provider {name!r} (choose from: {', '.join(PROVIDERS)})")


__all__ = ["PROVIDERS", "Provider", "make_provider"]
