"""Backends decide where commands run and where writes land.

``HermesBackend`` sends every command and write through the cell's guarded tool RPC
(``terminal``, ``read_file``, ``write_file``), so approvals and ``pre_tool_call`` hooks
apply. ``LocalBackend`` uses ``subprocess`` and the filesystem directly. Inside a Hermes
cell the default is ``HermesBackend``; the library never falls back to the local backend
on its own.
"""

from __future__ import annotations

import ctypes
import errno
import functools
import hashlib
import math
import os
import re
import secrets
import stat
import subprocess
import sys
import tempfile
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Protocol, cast

from codekit.errors import BudgetExhaustedError, CodekitError, EditError, ToolError
from codekit.run import RunResult

READ_PAGE_LINES = 2000
"""Lines per ``read_file`` page (the Hermes tool's maximum ``limit``)."""

# Hermes appends this line on timeout (tools/file_operations_search.py uses the same regex).
_TIMEOUT_MARKER = re.compile(r"\n?\[Command timed out after \d+s\]\s*$")
# The ``read_file`` gutter (``  12|``), for a Hermes without the cell-only ``text`` field.
_GUTTER = re.compile(r"^ *\d+\|", re.MULTILINE)
# A ``read_file`` refusal that a smaller page can avoid (older Hermes errors on the budget).
_PAGE_TOO_BIG = re.compile(r"char|budget|too large|exceed", re.IGNORECASE)
_DIGEST = r"(\d+):([0-9a-f]{64}|-)"


class Backend(Protocol):
    name: str

    def run(
        self, command: str, *, cwd: str | None, timeout: float | None, exact: bool
    ) -> RunResult: ...

    def write_text(
        self, path: Path, text: str, *, expect: str | None = None
    ) -> Mapping[str, object] | None:
        """Write ``text`` and return any write metadata; ``None`` means no metadata.

        With ``expect``, refuse unless the file still holds ``expect``.
        """
        ...


class HermesTools(Protocol):
    """The part of the generated ``hermes_tools`` module that codekit calls."""

    def terminal(
        self, command: str, timeout: int | None = None, workdir: str | None = None
    ) -> Any: ...

    def read_file(self, path: str, offset: int = 1, limit: int = 2000) -> Any: ...

    def write_file(self, path: str, content: str, cross_profile: bool = False) -> Any: ...


def unwrap(tool: str, result: Any) -> dict[str, Any]:
    """Return a tool result dict, or raise ``ToolError`` for an error envelope or a bad shape."""
    if not isinstance(result, dict):
        raise ToolError(tool, f"expected a dict result, got {type(result).__name__}", result)
    error = result.get("error")
    if error:
        message = str(error)
        if message.startswith("Tool call limit reached"):
            raise BudgetExhaustedError(tool, message, result)
        raise ToolError(tool, message, result)
    return result


class HermesBackend:
    """Commands and writes through the cell's guarded Hermes tool RPC."""

    name = "hermes"

    def __init__(self, tools: HermesTools) -> None:
        self.tools = tools

    def run(
        self, command: str, *, cwd: str | None, timeout: float | None, exact: bool
    ) -> RunResult:
        nonce = secrets.token_hex(8)
        begin, mid = (f"@@codekit:{nonce}:{tag}@@" for tag in ("begin", "stderr"))
        end = f"@@codekit:{nonce}:end:"
        # The terminal tool merges stderr into stdout, strips surrounding whitespace, and may
        # truncate, redact or rewrite the text. Exact mode frames stdout and stderr between
        # nonce markers and closes with the byte count and sha256 of each stream, measured
        # in the shell. The caller gets the bytes the command wrote, or ToolError: surviving
        # markers alone do not prove that nothing between them was cut. stdout is teed so a
        # timeout still shows partial output; a subshell keeps `exit` from skipping markers.
        sent = (
            "__ck_o=$(mktemp) && __ck_e=$(mktemp) && __ck_r=$(mktemp) || exit 125; "
            "__ck_sum() { { sha256sum || shasum -a 256 || openssl dgst -sha256 -r || echo -; } "
            "2>/dev/null | cut -c1-64; }; "
            f"printf '%s' {begin}; "
            f'{{ ( {command}\n) 2>"$__ck_e"; echo $? >"$__ck_r"; }} | tee "$__ck_o"; '
            f"printf '%s' {mid}; cat \"$__ck_e\"; "
            f"printf '%s%s:%s:%s:%s@@' {end} "
            '"$(wc -c <"$__ck_o" | tr -d \' \')" "$(__ck_sum <"$__ck_o")" '
            '"$(wc -c <"$__ck_e" | tr -d \' \')" "$(__ck_sum <"$__ck_e")"; '
            '__ck_rc=$(cat "$__ck_r"); rm -f "$__ck_o" "$__ck_e" "$__ck_r"; exit "$__ck_rc"'
            if exact
            else command
        )
        seconds = None if timeout is None else max(1, math.ceil(timeout))
        try:
            raw = self.tools.terminal(sent, timeout=seconds, workdir=cwd)
        except ValueError as exc:
            raise ToolError("terminal", f"result is not valid JSON ({exc})", None) from exc
        res = unwrap("terminal", raw)
        code = res.get("exit_code")
        if not isinstance(code, int):
            raise ToolError("terminal", f"exit_code is {code!r}, not an int", res)
        output = str(res.get("output") or "")
        spill = res.get("full_output_path")
        if isinstance(spill, str) and spill:
            # Bytes, then decode: text mode would translate CR and CRLF (F2).
            output = Path(spill).read_bytes().decode("utf-8", errors="replace")
        timed_out = False
        if code == 124:
            marker = _TIMEOUT_MARKER.search(output)
            if marker:
                timed_out = True
                output = output[: marker.start()]
        stderr: str | None = None
        if exact and timed_out:
            # Partial and unverified by design: RunResult.timed_out says so.
            start = output.find(begin)
            output = output[start + len(begin) :] if start >= 0 else output
            output = output.split(mid, 1)[0]
        elif exact:
            output, stderr = _unframe(output, begin, mid, end, res)
        return RunResult(
            command=command,
            returncode=code,
            output=output,
            stderr=stderr,
            backend=self.name,
            timed_out=timed_out,
            spill_path=spill if isinstance(spill, str) and spill else None,
        )

    def write_text(
        self, path: Path, text: str, *, expect: str | None = None
    ) -> Mapping[str, object]:
        # Hermes refuses to overwrite a file the task has not read in full, so read every page
        # through the guarded tool first. That read authorizes the write. With ``expect``,
        # the bytes on disk after it must equal the snapshot exactly: that sees any change
        # made before the read, and Hermes refuses a write_file whose file changed (mtime)
        # after it. The line view cannot be the authority: it hides CRLF and trailing-break
        # changes (round 2 F6). A missing file without ``expect`` is a create.
        seen = self._read_all(path)
        if expect is not None:
            removed = EditError(f"{path}: removed on disk before the guarded read; nothing written")
            if seen is None:
                raise removed
            try:
                now = path.read_bytes()
            except FileNotFoundError:
                raise removed from None
            if now != expect.encode("utf-8"):
                raise EditError(f"{path}: changed on disk during the edit; nothing written")
            # The guarded read must also show the snapshot: a read that a hook redacted or
            # rewrote does not authorize overwriting what it hid.
            if _lines_key("\n".join(seen)) != _lines_key(expect):
                raise EditError(
                    f"{path}: changed on disk before the guarded read (or the read was "
                    "redacted); nothing written"
                )
        try:
            reply = self.tools.write_file(str(path), text)
        except ValueError:
            raise ToolError("write_file", "result is not valid JSON; re-read the file") from None
        return unwrap("write_file", reply)

    def _read_all(self, path: Path) -> list[str] | None:
        """Every line of ``path`` through guarded ``read_file`` pages, or ``None`` if missing."""
        lines: list[str] = []
        offset, limit = 1, READ_PAGE_LINES
        while True:
            try:
                page = self.tools.read_file(str(path), offset=offset, limit=limit)
            except ValueError as exc:
                # The stub could not parse the result: a result hook broke the JSON.
                if limit == 1:
                    raise ToolError("read_file", f"result is not valid JSON ({exc})", None) from exc
                limit //= 2
                continue
            if isinstance(page, dict) and page.get("not_found"):
                return None
            if (
                isinstance(page, dict)
                and page.get("error")
                and limit > 1
                and _PAGE_TOO_BIG.search(str(page["error"]))
            ):
                limit //= 2
                continue
            page = unwrap("read_file", page)
            if page.get("truncated_lines"):
                raise ToolError(
                    "read_file",
                    f"{path}: has lines longer than read_file returns; a guarded overwrite "
                    "cannot be authorized",
                    page,
                )
            total = int(page.get("total_lines") or 0)
            body = page.get("text")
            if not isinstance(body, str):
                body = _GUTTER.sub("", str(page.get("content") or ""))
            got = body.split("\n") if offset <= total else []
            nxt = page.get("next_offset")
            step = nxt - offset if isinstance(nxt, int) and nxt > offset else limit
            if len(got) != min(step, max(total - offset + 1, 0)):
                # A result-rewriting hook (a context deflater, say) cut this page without
                # saying so. A smaller page may pass through whole; the snapshot comparison
                # in write_text stays the authority either way.
                if limit == 1:
                    raise ToolError(
                        "read_file",
                        f"{path}: line {offset} came back rewritten; a guarded overwrite "
                        "cannot be authorized",
                        page,
                    )
                limit //= 2
                continue
            lines.extend(got)
            offset += step
            if offset > total:
                return lines


def _lines_key(text: str) -> str:
    """The guarded read's line view of ``text``: a consistency check, never the authority."""
    return text.replace("\r\n", "\n").rstrip("\r\n")


def _unframe(output: str, begin: str, mid: str, end: str, res: dict[str, Any]) -> tuple[str, str]:
    """Split a framed exact-mode output and prove each stream is the bytes the shell wrote."""
    start = output.find(begin)
    split = output.find(mid, start + len(begin)) if start >= 0 else -1
    tail = (
        re.search(re.escape(end) + _DIGEST + ":" + _DIGEST + r"@@\s*\Z", output)
        if split >= 0
        else None
    )
    if tail is None or tail.start() < split:
        raise ToolError(
            "terminal",
            "output framing lost (truncated, rewritten or redacted); "
            "the exact output is not available",
            res,
        )
    out, err = output[start + len(begin) : split], output[split + len(mid) : tail.start()]
    for name, value, size, digest in (
        ("stdout", out, tail.group(1), tail.group(2)),
        ("stderr", err, tail.group(3), tail.group(4)),
    ):
        if digest == "-":
            # Round 2 F7: a length alone cannot see a same-length rewrite. Fail closed.
            raise ToolError(
                "terminal",
                "no sha256 tool in the shell (sha256sum, shasum or openssl), so the exact "
                "output cannot be verified",
                res,
            )
        data = value.encode("utf-8")
        if len(data) != int(size) or hashlib.sha256(data).hexdigest() != digest:
            raise ToolError(
                "terminal",
                f"exact {name} is not the bytes the command wrote ({len(data)} of {size} bytes "
                "after truncation, redaction, line-ending or encoding rewrites); "
                "the exact output is not available",
                res,
            )
    return out, err


class LocalBackend:
    """Commands through ``subprocess`` and writes straight to disk. Explicit opt-in in Hermes."""

    name = "local"

    def run(
        self, command: str, *, cwd: str | None, timeout: float | None, exact: bool
    ) -> RunResult:
        shell = "/bin/bash" if os.path.exists("/bin/bash") else None
        try:
            done = subprocess.run(
                command,
                shell=True,
                executable=shell,
                cwd=cwd,
                timeout=timeout,
                capture_output=True,
                stdin=subprocess.DEVNULL,
            )
        except subprocess.TimeoutExpired as exc:
            return RunResult(
                command=command,
                returncode=124,
                output=_text(exc.stdout),
                stderr=_text(exc.stderr),
                backend=self.name,
                timed_out=True,
            )
        # Bytes in, then decode: text mode would translate CR and CRLF (F5). Exact mode
        # refuses bytes that are not UTF-8 rather than substitute replacement characters.
        return RunResult(
            command=command,
            returncode=done.returncode,
            output=_decode(done.stdout, exact, "stdout"),
            stderr=_decode(done.stderr, exact, "stderr"),
            backend=self.name,
        )

    def write_text(self, path: Path, text: str, *, expect: str | None = None) -> None:
        # Write through a symlink to its target, as Hermes's write_file does, so a link such
        # as CLAUDE.md -> AGENTS.md stays a link.
        target = Path(os.path.realpath(path))
        data = text.encode("utf-8")
        if expect is None:
            staged = _stage(target, data)
            try:
                os.replace(staged, target)
            except BaseException:
                Path(staged).unlink(missing_ok=True)
                raise
            return
        _swap_in_if_unchanged(path, target, data, expect.encode("utf-8"))


def _swap_in_if_unchanged(shown: Path, target: Path, data: bytes, want: bytes) -> None:
    """Make ``target`` hold ``data`` only if it held ``want`` when the new bytes went live.

    A compare followed by a rename cannot promise that (round 2 F1): a writer can land
    between them. Instead the staged file and the target swap atomically
    (``renameat2(RENAME_EXCHANGE)``), so the staged name then holds exactly what the new
    bytes displaced. If that is not the snapshot, the swap is undone and the edit refused.
    Nothing another writer wrote is deleted: if the undo itself displaces a third version,
    that version is kept beside the target and named in the error.
    """
    try:
        if target.read_bytes() != want:
            raise EditError(f"{shown}: changed on disk during the edit; nothing written")
    except FileNotFoundError:
        raise EditError(f"{shown}: removed on disk during the edit; nothing written") from None
    staged = _stage(target, data)
    # True while the staged name may hold bytes that are not ours. Set before the
    # exchange: an interrupt can land as the syscall returns, after the swap happened.
    keep = True
    try:
        try:
            _exchange(staged, os.fspath(target))
        except FileNotFoundError:
            keep = False  # nothing was swapped: the staged file is still ours
            raise EditError(f"{shown}: removed on disk during the edit; nothing written") from None
        except OSError as exc:
            if exc.errno not in (errno.EINVAL, errno.ENOSYS, errno.EOPNOTSUPP):
                raise
            keep = False  # nothing was swapped: the staged file is still ours
            raise EditError(
                f"{shown}: no atomic exchange here (renameat2 RENAME_EXCHANGE: {exc.strerror}), "
                "so the write cannot be bound to the snapshot; nothing written"
            ) from exc
        if _regular_bytes(staged) == want:
            keep = False
            return  # the staged name holds the displaced snapshot; ``finally`` removes it
        # Another writer's file (or a link or directory put in its place) was displaced:
        # swap it back.
        _exchange(staged, os.fspath(target))
        if _regular_bytes(staged) != data:
            raise EditError(
                f"{shown}: changed on disk during the edit and again before it was undone; "
                f"the version the undo displaced is kept at {staged}; nothing written"
            )
        keep = False
        raise EditError(f"{shown}: changed on disk during the edit; nothing written")
    finally:
        if not keep:
            Path(staged).unlink(missing_ok=True)


def _regular_bytes(path: str) -> bytes | None:
    """The bytes of a regular file at ``path`` (no link followed), else ``None``."""
    try:
        if not stat.S_ISREG(os.lstat(path).st_mode):
            return None
        return Path(path).read_bytes()
    except OSError:
        return None


def _stage(target: Path, data: bytes) -> str:
    """Write ``data`` to a synced temporary file beside ``target``, with its mode."""
    mode = target.stat().st_mode & 0o7777 if target.exists() else None
    fd, staged = tempfile.mkstemp(dir=target.parent, prefix=f".{target.name}.", suffix=".codekit")
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        if mode is not None:
            os.chmod(staged, mode)
    except BaseException:
        Path(staged).unlink(missing_ok=True)
        raise
    return staged


_AT_FDCWD = -100
_RENAME_EXCHANGE = 2


@functools.cache
def _renameat2() -> Any:
    if not sys.platform.startswith("linux"):
        return None
    try:
        fn = ctypes.CDLL(None, use_errno=True).renameat2
    except (AttributeError, OSError):
        return None
    fn.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
    fn.restype = ctypes.c_int
    return fn


def _exchange(a: str, b: str) -> None:
    """Swap the files at ``a`` and ``b`` atomically, or raise ``OSError``."""
    fn = _renameat2()
    if fn is None:
        raise OSError(errno.ENOSYS, "renameat2 is not available on this platform")
    if fn(_AT_FDCWD, os.fsencode(a), _AT_FDCWD, os.fsencode(b), _RENAME_EXCHANGE) != 0:
        code = ctypes.get_errno()
        raise OSError(code, os.strerror(code), a, None, b)


def _decode(data: bytes, exact: bool, stream: str) -> str:
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError as exc:
        if exact:
            raise ToolError(
                "subprocess", f"{stream} is not UTF-8 ({exc.reason} at byte {exc.start})", None
            ) from exc
        return data.decode("utf-8", errors="replace")


def _text(value: str | bytes | None) -> str:
    if value is None:
        return ""
    return value.decode("utf-8", "replace") if isinstance(value, bytes) else value


_active: Backend | None = None


def in_hermes_cell() -> bool:
    """True when this process is an ``execute_code`` cell with a tool RPC channel."""
    return bool(os.environ.get("HERMES_RPC_SOCKET") or os.environ.get("HERMES_RPC_DIR"))


def get_backend() -> Backend:
    """The active backend: set explicitly, else Hermes inside a cell, else local."""
    global _active
    if _active is None:
        _active = _detect()
    return _active


def set_backend(backend: Backend | None) -> None:
    """Pin a backend (``None`` returns to detection). Use ``LocalBackend()`` to opt out."""
    global _active
    _active = backend


def _detect() -> Backend:
    if not in_hermes_cell():
        return LocalBackend()
    try:
        import hermes_tools  # type: ignore[import-not-found]
    except ImportError as exc:
        raise CodekitError(
            "inside a Hermes cell but hermes_tools is not importable; refusing to fall "
            "back to unguarded subprocess (call set_backend(LocalBackend()) to opt in)"
        ) from exc
    return HermesBackend(cast(HermesTools, hermes_tools))
