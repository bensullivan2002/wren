"""What a tool is, and the small pieces every tool shares.

A tool has two halves:

  * what the MODEL sees: a name, a description and a JSON Schema for its
    arguments (`spec()`). That's all the model ever knows about it, so the
    description is effectively a prompt: it decides when and how the model
    uses the tool.
  * what WREN runs: the `run()` method, ordinary Python.

Both halves need to agree on the arguments, so each tool declares them ONCE,
as a small Pydantic model called `Input`. From that one definition we get:

  * the JSON Schema sent to the model       (`Tool.spec`)
  * the checking of what the model sends    (`Tool.parse`)
  * a typed object for `run()` to work with (`args.path`, not `args["path"]`)

The model asks for a tool by name with some JSON arguments; the registry
parses them, calls `run()`, and sends the result back. See registry.py.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, ClassVar

from pydantic import BaseModel, ConfigDict, ValidationError
from pydantic.json_schema import GenerateJsonSchema

from wren.messages import ToolSpec
from wren.tools.permissions import FileChange, PermissionRequest


class ToolError(Exception):
    pass


@dataclass
class ToolResult:
    content: str
    summary: str = ""
    is_error: bool = False
    change: FileChange | None = None


@dataclass
class ToolContext:
    root: Path

    should_stop: Callable[[], bool] = lambda: False

    def check_stop(self) -> None:
        if self.should_stop():
            raise ToolError("Stopped by the user.")


class ToolInput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Tool:
    name: ClassVar[str]
    description: ClassVar[str]
    Input: ClassVar[type[ToolInput]] = ToolInput

    def spec(self) -> ToolSpec:
        return ToolSpec(self.name, self.description, schema_for(self.Input))

    def parse(self, args: Any) -> ToolInput:
        if not isinstance(args, dict):
            raise ToolError(
                f"Tool arguments must be a JSON object, not {type(args).__name__}."
            )
        try:
            return self.Input.model_validate(args)
        except ValidationError as e:
            problems = "; ".join(_describe_problem(error) for error in e.errors())
            accepted = ", ".join(self.Input.model_fields) or "none"
            raise ToolError(
                f"Invalid arguments: {problems}. (Accepted arguments: {accepted}.)"
            ) from None

    def permission(self, args: Any, ctx: ToolContext) -> PermissionRequest | None:
        return None

    def run(self, args: Any, ctx: ToolContext) -> ToolResult:
        raise NotImplementedError


class _NoTitles(GenerateJsonSchema):
    def field_title_should_be_set(self, schema: Any) -> bool:
        return False


def schema_for(model: type[BaseModel]) -> dict[str, Any]:
    schema = model.model_json_schema(schema_generator=_NoTitles)
    schema.pop("title", None)
    schema.pop("description", None)
    return schema


def _describe_problem(error: Any) -> str:
    name = ".".join(str(part) for part in error["loc"])
    if error["type"] == "missing":
        return f"missing required argument '{name}'"
    if error["type"] == "extra_forbidden":
        return f"unknown argument '{name}'"
    value = repr(error["input"])
    if len(value) > 40:
        value = value[:39] + "…"
    return f"'{name}': {error['msg']} (got {value})"
