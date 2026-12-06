"""The one interface every model provider implements.

This is the seam between "Wren" and "a model". Anything on the other side of
it (HTTP, SDKs, provider-specific JSON) is the provider's business. Anything
on this side only speaks the neutral types from wren.messages.

`Protocol` means "any class with these attributes and methods counts as a
Provider". Providers don't need to inherit from anything; they just need the
right shape (this is called structural typing, or "duck typing with a type
checker").
"""

from __future__ import annotations

from collections.abc import Generator, Sequence
from typing import Protocol

from wren.messages import Message, Prices, StreamEvent, ToolSpec


class Provider(Protocol):
    name: str
    model: str
    billing: str

    effort: str | None

    def efforts(self) -> list[str]: ...

    def default_effort(self) -> str | None: ...

    def models(self) -> list[str]: ...

    def context_window(self) -> int | None: ...

    def prices(self) -> Prices | None: ...

    def stream(
        self,
        *,
        system: str,
        messages: list[Message],
        tools: Sequence[ToolSpec] = (),
        max_tokens: int,
    ) -> Generator[StreamEvent, None, None]: ...
