"""Drop-in versions of the three helpers ``hermes_tools`` generates.

``from codekit.compat import json_parse, shell_quote, retry`` behaves like the generated
module (Hermes commit 2df06246e1, ``tools/code_execution_tool.py``), so cells can move to
codekit without changing call sites.
"""

from __future__ import annotations

import json
import shlex
import time
from collections.abc import Callable
from typing import Any, TypeVar

T = TypeVar("T")


def json_parse(text: str) -> Any:
    """``json.loads`` with ``strict=False`` that also drops a leading UTF-8 BOM."""
    if isinstance(text, str) and text.startswith("\ufeff"):
        text = text[1:]
    return json.loads(text, strict=False)


def shell_quote(s: str) -> str:
    """Quote ``s`` as one shell word."""
    return shlex.quote(s)


def retry(fn: Callable[[], T], max_attempts: int = 3, delay: float = 2) -> T:
    """Call ``fn`` up to ``max_attempts`` times with exponential backoff (``delay * 2**n``).

    One deliberate difference: ``max_attempts < 1`` raises ``ValueError`` here, where the
    generated helper raises ``TypeError`` from ``raise None``.
    """
    last_err: Exception | None = None
    for attempt in range(max_attempts):
        try:
            return fn()
        except Exception as exc:
            last_err = exc
            if attempt < max_attempts - 1:
                time.sleep(delay * (2**attempt))
    if last_err is None:
        raise ValueError("max_attempts must be at least 1")
    raise last_err
