"""Typed errors. Every helper failure is a ``CodekitError`` subclass, never a bare ``KeyError``."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from codekit.run import RunResult


class CodekitError(Exception):
    """Base class for every error this library raises."""


class ToolError(CodekitError):
    """A Hermes tool call returned an error envelope (a guard refusal, a denial, a bad shape)."""

    def __init__(self, tool: str, message: str, payload: Any = None) -> None:
        super().__init__(f"{tool}: {message}")
        self.tool = tool
        self.message = message
        self.payload = payload


class BudgetExhaustedError(ToolError):
    """The cell used its whole ``code_execution.max_tool_calls`` budget."""


class CommandError(CodekitError):
    """A command exited non-zero (or timed out) and the caller asked for ``check``."""

    def __init__(self, result: RunResult) -> None:
        what = "timed out" if result.timed_out else f"exited {result.returncode}"
        tail = (result.stderr if result.stderr else result.output)[-500:]
        super().__init__(f"{result.command!r} {what}: {tail}")
        self.result = result


class AnchorError(CodekitError):
    """An edit anchor did not occur exactly once, so the edit would be ambiguous or a no-op."""

    def __init__(self, index: int, anchor: str, count: int) -> None:
        found = "not found" if count == 0 else f"found {count} times"
        if count >= 2:
            found = "found 2 or more times"
        super().__init__(f"replacement {index}: anchor {anchor[:60]!r} {found}; need exactly 1")
        self.index = index
        self.anchor = anchor
        self.count = count


class EditError(CodekitError):
    """A file edit could not be applied safely (decode failure, concurrent change, bad write)."""


class YamlSubsetError(CodekitError):
    """The text uses YAML outside the supported subset. The parser refuses rather than guesses."""

    def __init__(self, line: int, reason: str) -> None:
        super().__init__(f"line {line}: {reason}")
        self.line = line
        self.reason = reason


class JsonError(CodekitError, json.JSONDecodeError):
    """Text is not the JSON the caller asked for.

    A ``json.JSONDecodeError`` too, so existing ``except`` clauses still catch it. The
    message names the cause (empty input, text before the JSON, trailing text, a second
    document, a malformed number, Hermes output truncation) and quotes at most 40
    characters around ``pos``.
    """

    def __init__(self, reason: str, doc: str, pos: int, document: int | None = None) -> None:
        json.JSONDecodeError.__init__(self, reason, doc, pos)
        self.reason = reason
        self.document = document


class KanbanError(CodekitError):
    """A kanban board could not be resolved or read."""
