"""Typed errors. Every helper failure is a ``CodekitError`` subclass, never a bare ``KeyError``."""

from __future__ import annotations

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


class KanbanError(CodekitError):
    """A kanban board could not be resolved or read."""
