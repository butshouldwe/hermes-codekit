"""Run a shell command through the active backend and get a typed result."""

from __future__ import annotations

import os
import shlex
from collections.abc import Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from codekit.errors import CommandError

if TYPE_CHECKING:
    from codekit.backend import Backend


@dataclass(frozen=True, slots=True)
class RunResult:
    """One finished command.

    ``output`` is stdout for the local backend. The Hermes ``terminal`` tool merges stdout
    and stderr and strips surrounding whitespace, so a plain Hermes run returns both
    streams in ``output`` and ``stderr`` is ``None``; Hermes may also strip ANSI escapes,
    redact secrets and truncate. ``exact=True`` returns the streams apart and byte-for-byte
    as the command wrote them, checked against a length and sha256 taken in the shell, or
    raises ``ToolError`` when any of those rewrites touched them. A timed-out exact run is
    the exception: its partial stdout is returned unverified, with ``timed_out`` set.
    """

    command: str
    returncode: int
    output: str
    stderr: str | None
    backend: str
    timed_out: bool = False
    spill_path: str | None = None

    @property
    def ok(self) -> bool:
        return self.returncode == 0 and not self.timed_out

    def check(self) -> RunResult:
        """Return ``self``, or raise ``CommandError`` when the command failed."""
        if not self.ok:
            raise CommandError(self)
        return self

    def json(self) -> Any:
        """Parse ``output`` as one JSON document with ``loads_json``; raises ``JsonError``."""
        from codekit.data import loads_json

        return loads_json(self.output)

    def json_stream(self) -> list[Any]:
        """Parse ``output`` as JSON Lines or several documents with ``loads_json_stream``."""
        from codekit.data import loads_json_stream

        return loads_json_stream(self.output)


def to_command(cmd: str | Sequence[str]) -> str:
    """A string passes through as shell text; a sequence is quoted word by word."""
    if isinstance(cmd, str):
        return cmd
    words = list(cmd)
    if not words:
        raise ValueError("empty command")
    return shlex.join(os.fspath(w) for w in words)


def run(
    cmd: str | Sequence[str],
    *,
    cwd: str | os.PathLike[str] | None = None,
    timeout: float | None = None,
    check: bool = False,
    exact: bool = False,
    backend: Backend | None = None,
) -> RunResult:
    """Run ``cmd`` and return a ``RunResult``.

    ``exact=True`` asks the backend to keep the output byte-faithful (leading and trailing
    whitespace included) or raise; parsers of machine formats need it. Inside Hermes the
    command goes through the guarded ``terminal`` tool and uses one tool call of the cell
    budget.
    """
    from codekit.backend import get_backend

    chosen = backend if backend is not None else get_backend()
    result = chosen.run(
        to_command(cmd),
        cwd=None if cwd is None else os.fspath(cwd),
        timeout=timeout,
        exact=exact,
    )
    return result.check() if check else result
