"""Exact, all-or-nothing text edits.

Mined corpus: ``assert s.count(a)==1; s=s.replace(a,b)`` written by hand in about 60
sessions (2,271 calls). ``str.count`` misses overlapping matches, so an anchor such as
``"aa"`` in ``"aaa"`` passes that check while sitting at two positions. This module counts
overlapping occurrences.
"""

from __future__ import annotations

import difflib
import os
from collections.abc import Sequence
from dataclasses import dataclass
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
    path: str
    changed: bool
    diff: str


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
    equal the intended text.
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
    chosen.write_text(target, new_text, expect=old_text)
    if target.read_bytes() != new_text.encode("utf-8"):
        raise EditError(f"{target}: bytes on disk differ from the intended edit after writing")
    return EditResult(os.fspath(target), True, diff)
