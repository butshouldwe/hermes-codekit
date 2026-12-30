"""Git plumbing with typed results. Commands go through ``run`` (guarded inside Hermes)."""

from __future__ import annotations

import hashlib
import os
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from codekit.run import RunResult, run

if TYPE_CHECKING:
    from codekit.backend import Backend


@dataclass(frozen=True, slots=True)
class StatusEntry:
    """One ``git status --porcelain=v1`` entry. ``index``/``worktree`` are the X and Y codes."""

    index: str
    worktree: str
    path: str
    orig_path: str | None = None

    @property
    def untracked(self) -> bool:
        return self.index == "?" and self.worktree == "?"


def parse_status_z(raw: str) -> list[StatusEntry]:
    """Parse ``git status --porcelain=v1 -z`` output.

    Each entry is ``XY PATH\\0``; a rename or copy (X or Y is R or C) is followed by
    ``ORIG\\0``. Raises ``ValueError`` on a malformed record instead of guessing.
    """
    entries: list[StatusEntry] = []
    fields = raw.split("\0")
    if fields and fields[-1] == "":
        fields.pop()
    i = 0
    while i < len(fields):
        record = fields[i]
        if len(record) < 4 or record[2] != " ":
            raise ValueError(f"malformed porcelain record {record!r}")
        x, y, path = record[0], record[1], record[3:]
        orig = None
        if x in "RC" or y in "RC":
            i += 1
            if i >= len(fields):
                raise ValueError(f"rename record {record!r} has no source path")
            orig = fields[i]
        entries.append(StatusEntry(x, y, path, orig))
        i += 1
    return entries


def blob_sha1(data: bytes) -> str:
    """The object id ``git hash-object`` gives ``data`` (SHA-1 repositories)."""
    return hashlib.sha1(b"blob %d\0" % len(data) + data, usedforsecurity=False).hexdigest()


def hash_file(path: str | os.PathLike[str]) -> str:
    """``git hash-object <path>`` without a tool call: reads the file (following symlinks)."""
    return blob_sha1(Path(path).read_bytes())


class Git:
    """Git commands against one repository via ``git -C <repo>``."""

    def __init__(self, repo: str | os.PathLike[str], *, backend: Backend | None = None) -> None:
        self.repo = os.fspath(repo)
        self.backend = backend

    def run(self, *args: str, exact: bool = True) -> RunResult:
        """Run ``git -C <repo> <args>``; raises ``CommandError`` on a non-zero exit."""
        return run(["git", "-C", self.repo, *args], check=True, exact=exact, backend=self.backend)

    def rev_parse(self, rev: str = "HEAD") -> str:
        return self.run("rev-parse", "--verify", "--end-of-options", rev).output.strip()

    def merge_base(self, a: str, b: str) -> str:
        return self.run("merge-base", "--end-of-options", a, b).output.strip()

    def ahead_behind(self, base: str, head: str = "HEAD") -> tuple[int, int]:
        """``(ahead, behind)``: commits on ``head`` not on ``base``, and the reverse."""
        out = self.run("rev-list", "--left-right", "--count", f"{base}...{head}").output.split()
        if len(out) != 2:
            raise ValueError(f"unexpected rev-list output {out!r}")
        behind, ahead = int(out[0]), int(out[1])
        return ahead, behind

    def changed_files(self, base: str, head: str = "HEAD") -> list[str]:
        """Paths changed since the merge base of ``base`` and ``head``.

        A rename lists both the old and the new path (``--no-renames``), so the answer
        does not depend on the user's ``diff.renames`` setting.
        """
        raw = self.run("diff", "--no-renames", "--name-only", "-z", f"{base}...{head}", "--").output
        return [p for p in raw.split("\0") if p]

    def show(self, rev: str, path: str) -> str:
        """Return exact text at ``rev``. Invalid UTF-8 raises ``ToolError``."""
        return self.run("show", f"{rev}:{path}").output

    def status(self, paths: Sequence[str] = ()) -> list[StatusEntry]:
        raw = self.run("status", "--porcelain=v1", "-z", "--", *paths).output
        return parse_status_z(raw)
