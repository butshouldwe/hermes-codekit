"""Exact, all-or-nothing text edits.

Mined corpus: ``assert s.count(a)==1; s=s.replace(a,b)`` written by hand in about 60
sessions (2,271 calls). ``str.count`` misses overlapping matches, so an anchor such as
``"aa"`` in ``"aaa"`` passes that check while sitting at two positions. This module counts
overlapping occurrences.
"""

from __future__ import annotations

import difflib
import os
import warnings
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from itertools import islice
from pathlib import Path
from typing import TYPE_CHECKING

from codekit.errors import AnchorError, EditError

if TYPE_CHECKING:
    from codekit.backend import Backend


def occurrences(text: str, anchor: str, limit: int = 2) -> int:
    """Overlapping occurrences of ``anchor`` in ``text``, counted up to ``limit``."""
    if not anchor:
        raise ValueError("empty anchor")
    count, start = 0, text.find(anchor)
    while start >= 0 and count < limit:
        count += 1
        start = text.find(anchor, start + 1)
    return count


def apply_replacements(text: str, pairs: Sequence[tuple[str, str]]) -> str:
    """Apply ``(old, new)`` pairs in order; each ``old`` must occur exactly once at its turn.

    Each pair sees the text the previous pairs produced. Raises ``AnchorError`` (and
    returns nothing) when any anchor is missing or ambiguous, so a caller never gets a
    partial edit.
    """
    for index, (old, new) in enumerate(pairs):
        if not old:
            raise AnchorError(index, old, 0)
        count = occurrences(text, old)
        if count != 1:
            raise AnchorError(index, old, count)
        text = text.replace(old, new, 1)
    return text


@dataclass(frozen=True, slots=True)
class EditResult:
    """A verified edit and any metadata the backend returned for the write.

    A mapping under ``lint`` and strings under ``lsp_diagnostics`` and ``warning``
    populate the named fields without rewriting their values. All other keys,
    including known keys with unexpected types, are kept unchanged in ``extra``.
    A no-op or a backend that returns ``None`` supplies no metadata.
    """

    path: str
    changed: bool
    diff: str
    lint: Mapping[str, object] | None = field(default=None, hash=False)
    diagnostics: str | None = field(default=None, hash=False)
    warning: str | None = field(default=None, hash=False)
    extra: Mapping[str, object] = field(default_factory=dict, hash=False)


class EditLintWarning(UserWarning):
    """A verified edit returned a lint error or language server diagnostics."""


def _preview(value: object) -> str:
    """Show up to three non-blank lines of tool text, with control characters escaped."""
    if not isinstance(value, str):
        return ""
    lines = (line.strip() for line in value.split("\n") if line.strip())
    return "; ".join(repr(line[:240]) for line in islice(lines, 3))


def replace_once(
    path: str | os.PathLike[str],
    pairs: Sequence[tuple[str, str]],
    *,
    backend: Backend | None = None,
) -> EditResult:
    """Apply ``pairs`` to a UTF-8 file and write it back through the backend.

    Line endings and the final newline are kept, because the edit works on the exact
    decoded bytes. The write is bound to those bytes: the backend refuses it, and writes
    nothing, when the file no longer holds them (see ``LocalBackend.write_text`` and
    ``HermesBackend.write_text`` for how each binds). After writing, the bytes on disk must
    equal the intended text. Findings from a successful write are advisory. A lint
    error or non-empty diagnostics emits one ``EditLintWarning`` per edit.
    """
    from codekit.backend import get_backend

    target = Path(path)
    before = target.read_bytes()
    try:
        old_text = before.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise EditError(f"{target}: not UTF-8 ({exc.reason} at byte {exc.start})") from exc
    new_text = apply_replacements(old_text, pairs)
    if new_text == old_text:
        return EditResult(os.fspath(target), False, "")
    diff = "".join(
        difflib.unified_diff(
            old_text.splitlines(keepends=True),
            new_text.splitlines(keepends=True),
            fromfile=f"a/{target.name}",
            tofile=f"b/{target.name}",
        )
    )
    if target.read_bytes() != before:
        raise EditError(f"{target}: changed on disk during the edit; nothing written")
    chosen = backend if backend is not None else get_backend()
    # ``expect`` binds the write to this snapshot: the backend refuses if the read that
    # authorizes the write shows anything else.
    reply = chosen.write_text(target, new_text, expect=old_text)
    if target.read_bytes() != new_text.encode("utf-8"):
        raise EditError(f"{target}: bytes on disk differ from the intended edit after writing")

    extra = dict(reply) if reply is not None else {}
    lint = raw_lint if isinstance(raw_lint := extra.get("lint"), Mapping) else None
    diagnostics = raw_lsp if isinstance(raw_lsp := extra.get("lsp_diagnostics"), str) else None
    warning = raw_warning if isinstance(raw_warning := extra.get("warning"), str) else None
    for key, value in (("lint", lint), ("lsp_diagnostics", diagnostics), ("warning", warning)):
        if value is not None:
            del extra[key]
    findings = []
    if lint is not None and lint.get("status") == "error":
        detail = _preview(lint.get("output")) or _preview(lint.get("message"))
        findings.append(f"lint error: {detail}" if detail else "lint error")
    if diagnostics:
        detail = _preview(diagnostics)
        findings.append(f"diagnostics: {detail}" if detail else "diagnostics")
    if findings:
        # Do not deduplicate by call site or turn a completed write into an error under -Werror.
        message = f"{os.fspath(target)!r}: {'; '.join(findings)}"
        with warnings.catch_warnings():
            warnings.simplefilter("always", EditLintWarning)
            warnings.warn(message, EditLintWarning, stacklevel=2)
    return EditResult(
        os.fspath(target),
        True,
        diff,
        lint=lint,
        diagnostics=diagnostics,
        warning=warning,
        extra=extra,
    )
