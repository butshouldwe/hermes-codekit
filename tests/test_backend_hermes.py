"""HermesBackend behaviour that needs a scripted tool result.

The real RPC path is covered in tests/contract; these cases need responses the real tools
only give under conditions a unit test cannot cause (spill files, budget exhaustion,
framing damage).
"""

import hashlib
import json
import re
import shutil
import subprocess
import warnings
from collections.abc import Callable
from pathlib import Path
from typing import Any, Literal

import pytest

from codekit.backend import HermesBackend, get_backend, in_hermes_cell, set_backend
from codekit.edit import EditLintWarning, replace_once
from codekit.errors import BudgetExhaustedError, CodekitError, EditError, JsonError, ToolError
from codekit.run import run


class Scripted:
    def __init__(self, *results: Any) -> None:
        self.results = list(results)
        self.calls: list[tuple[str, dict[str, Any]]] = []

    def _next(self, name: str, **kw: Any) -> Any:
        self.calls.append((name, kw))
        result = self.results.pop(0)
        return result(**kw) if callable(result) else result

    def terminal(self, command: str, timeout: int | None = None, workdir: str | None = None) -> Any:
        return self._next("terminal", command=command, timeout=timeout, workdir=workdir)

    def read_file(self, path: str, offset: int = 1, limit: int = 2000) -> Any:
        return self._next("read_file", path=path, offset=offset, limit=limit)

    def write_file(self, path: str, content: str, cross_profile: bool = False) -> Any:
        return self._next("write_file", path=path, content=content)


def test_merged_output_and_no_stderr() -> None:
    tools = Scripted({"output": "a\nerr", "exit_code": 3, "error": None})
    r = HermesBackend(tools).run("x", cwd="/w", timeout=1.5, exact=False)
    assert (r.output, r.stderr, r.returncode) == ("a\nerr", None, 3)
    assert tools.calls[0][1] == {"command": "x", "timeout": 2, "workdir": "/w"}


def test_error_envelope_raises_tool_error() -> None:
    tools = Scripted({"error": "blocked by policy"})
    with pytest.raises(ToolError, match="blocked by policy"):
        HermesBackend(tools).run("x", cwd=None, timeout=None, exact=False)


def test_budget_exhaustion_has_its_own_type() -> None:
    msg = "Tool call limit reached (50). No more tool calls allowed in this execution."
    with pytest.raises(BudgetExhaustedError):
        HermesBackend(Scripted({"error": msg})).run("x", cwd=None, timeout=None, exact=False)


def test_non_dict_result_is_a_tool_error() -> None:
    with pytest.raises(ToolError, match="expected a dict"):
        HermesBackend(Scripted("oops")).run("x", cwd=None, timeout=None, exact=False)


def test_spilled_output_is_read_back_in_full(tmp_path: Path) -> None:
    spill = tmp_path / "full.txt"
    spill.write_text("x" * 100_000)
    tools = Scripted(
        {
            "output": "x" * 10 + "[truncated]",
            "exit_code": 0,
            "error": None,
            "full_output_path": str(spill),
        }
    )
    r = HermesBackend(tools).run("seq", cwd=None, timeout=None, exact=False)
    assert len(r.output) == 100_000 and r.spill_path == str(spill)


@pytest.mark.parametrize("method", ["json", "json_stream"])
@pytest.mark.parametrize("has_spill", [False, True])
def test_run_result_parses_full_json_or_names_the_cut(
    tmp_path: Path, method: str, has_spill: bool
) -> None:
    value = "abc123"
    reply = {
        "output": '"ab\n\n... [OUTPUT TRUNCATED - 2 chars omitted out of 8 total] ...\n\n23"',
        "exit_code": 0,
    }
    if has_spill:
        spill = tmp_path / "full.json"
        spill.write_bytes(json.dumps(value).encode())
        reply["full_output_path"] = str(spill)
    result = run("example", backend=HermesBackend(Scripted(reply)))
    parse = result.json if method == "json" else result.json_stream
    if has_spill:
        assert parse() == (value if method == "json" else [value])
    else:
        with pytest.raises(JsonError, match="Hermes truncated output"):
            parse()


def test_exact_mode_refuses_when_framing_is_lost() -> None:
    tools = Scripted({"output": "...truncated middle...", "exit_code": 0, "error": None})
    with pytest.raises(ToolError, match="framing lost"):
        HermesBackend(tools).run("x", cwd=None, timeout=None, exact=True)


def test_timeout_is_detected_from_hermes_shape() -> None:
    tools = Scripted({"output": "[Command timed out after 1s]", "exit_code": 124, "error": None})
    r = HermesBackend(tools).run("sleep 9", cwd=None, timeout=1, exact=True)
    assert r.timed_out and not r.ok


def _disk(tmp_path: Path, text: str) -> Path:
    """The file on disk holds the snapshot, as it does when replace_once calls the backend."""
    f = tmp_path / "f"
    f.write_bytes(text.encode())
    return f


def _page(lines: list[str], offset: int, count: int, total: int, **extra: Any) -> dict[str, Any]:
    chunk = lines[offset - 1 : offset - 1 + count]
    gutter = "\n".join(f"{offset + i}|{ln}" for i, ln in enumerate(chunk))
    return {"total_lines": total, "content": gutter, "text": "\n".join(chunk), **extra}


def test_write_reads_every_page_before_writing(tmp_path: Path) -> None:
    lines = [f"l{i}" for i in range(4500)]
    tools = Scripted(
        _page(lines, 1, 2000, 4500),
        _page(lines, 2001, 2000, 4500),
        _page(lines, 4001, 2000, 4500),
        {"bytes_written": 1},
    )
    f = _disk(tmp_path, "\n".join(lines) + "\n")
    HermesBackend(tools).write_text(f, "x", expect="\n".join(lines) + "\n")
    assert [c[1].get("offset") for c in tools.calls[:3]] == [1, 2001, 4001]
    assert tools.calls[3][0] == "write_file"


@pytest.mark.parametrize("action", ["default", "error"])
@pytest.mark.parametrize("source", ["lint", "diagnostics", "both"])
def test_edit_warns_on_each_write_with_findings(
    tmp_path: Path, action: Literal["default", "error"], source: str
) -> None:
    f = _disk(tmp_path, "old\n")
    lint_error = source in {"lint", "both"}
    diagnostics = source in {"diagnostics", "both"}
    reply: dict[str, object] = {}
    if lint_error:
        reply["lint"] = {"status": "error", "output": "unclosed bracket\n"}
    if diagnostics:
        reply["lsp_diagnostics"] = "Diagnostics:\n<diagnostics>\nERROR [1:2] missing field"

    def write(content: str, **_: Any) -> dict[str, object]:
        f.write_text(content)
        return reply

    with warnings.catch_warnings(record=True) as seen:
        warnings.simplefilter(action)
        for old, new in (("old", "new"), ("new", "end")):
            tools = Scripted(_page([old], 1, 1, 1), write)
            assert replace_once(f, [(old, new)], backend=HermesBackend(tools)).changed
    assert f.read_text() == "end\n"
    assert len(seen) == 2
    for record in seen:
        assert issubclass(record.category, UserWarning)
        assert record.category is EditLintWarning
        message = str(record.message)
        assert str(f) in message
        assert ("unclosed bracket" in message) == lint_error
        assert ("missing field" in message) == diagnostics


@pytest.mark.parametrize("status", ["ok", "skipped", None])
def test_edit_is_silent_without_findings(tmp_path: Path, status: str | None) -> None:
    f = _disk(tmp_path, "old\n")

    def write(content: str, **_: Any) -> dict[str, object]:
        f.write_text(content)
        reply: dict[str, object] = {"warning": "tool note", "lsp_diagnostics": ""}
        if status is not None:
            reply["lint"] = {"status": status, "output": "not a lint error"}
        return reply

    with warnings.catch_warnings(record=True) as seen:
        warnings.simplefilter("always")
        result = replace_once(
            f, [("old", "new")], backend=HermesBackend(Scripted(_page(["old"], 1, 1, 1), write))
        )
    assert not seen
    assert result.warning == "tool note"


def test_write_invalid_json_reply_raises_tool_error_without_retry(tmp_path: Path) -> None:
    f = _disk(tmp_path, "old\n")

    def broken(content: str, **_: Any) -> dict[str, object]:
        f.write_text(content)
        raise ValueError("invalid reply with arbitrary text")

    tools = Scripted(_page(["old"], 1, 1, 1), broken)
    with pytest.raises(ToolError, match="write_file: result is not valid JSON") as info:
        replace_once(f, [("old", "new")], backend=HermesBackend(tools))
    assert "arbitrary text" not in str(info.value)
    assert [name for name, _ in tools.calls] == ["read_file", "write_file"]
    assert f.read_text() == "new\n"


def test_write_follows_next_offset_when_the_char_budget_cuts_a_page(tmp_path: Path) -> None:
    # F4: the pinned image's read budget ends a page early and reports next_offset.
    lines = [f"l{i}" for i in range(1501)]
    tools = Scripted(
        _page(lines, 1, 500, 1501, truncated=True, next_offset=501),
        _page(lines, 501, 1001, 1501),
        {"bytes_written": 1},
    )
    f = _disk(tmp_path, "\n".join(lines) + "\n")
    HermesBackend(tools).write_text(f, "x", expect="\n".join(lines) + "\n")
    assert [c[1].get("offset") for c in tools.calls[:2]] == [1, 501]
    assert tools.calls[2][0] == "write_file"


def test_write_shrinks_the_page_after_a_char_limit_refusal(tmp_path: Path) -> None:
    lines = [f"l{i}" for i in range(10)]
    tools = Scripted(
        {"error": "Read output exceeds the 100,000 character limit; use a smaller limit"},
        _page(lines, 1, 10, 10),
        {"bytes_written": 1},
    )
    f = _disk(tmp_path, "\n".join(lines) + "\n")
    HermesBackend(tools).write_text(f, "x", expect="\n".join(lines) + "\n")
    assert [c[1].get("limit") for c in tools.calls[:2]] == [2000, 1000]


def test_write_refuses_when_the_guarded_read_saw_other_content(tmp_path: Path) -> None:
    # F1: the guarded read is what authorizes the write, so it must match the snapshot.
    tools = Scripted(
        {"total_lines": 1, "content": "1|concurrent writer", "text": "concurrent writer"}
    )
    f = _disk(tmp_path, "old\n")
    with pytest.raises(EditError, match="changed on disk"):
        HermesBackend(tools).write_text(f, "new\n", expect="old\n")
    assert [c[0] for c in tools.calls] == ["read_file"]


def test_write_shrinks_the_page_when_a_hook_rewrote_it(tmp_path: Path) -> None:
    lines = [f"l{i}" for i in range(6)]
    deflated = {"total_lines": 6, "content": "", "text": "l0\n[deflated]\nl5"}
    tools = Scripted(deflated, _page(lines, 1, 1000, 6), {"bytes_written": 1})
    f = _disk(tmp_path, "\n".join(lines) + "\n")
    HermesBackend(tools).write_text(f, "x", expect="\n".join(lines) + "\n")
    assert [c[1].get("limit") for c in tools.calls[:2]] == [2000, 1000]


def test_write_shrinks_the_page_when_a_hook_broke_the_json(tmp_path: Path) -> None:
    lines = ["a", "b"]

    def broken(**_: Any) -> Any:
        raise ValueError("Invalid control character at: line 1 column 9")

    tools = Scripted(broken, _page(lines, 1, 1000, 2), {"bytes_written": 1})
    f = _disk(tmp_path, "a\nb\n")
    HermesBackend(tools).write_text(f, "x", expect="a\nb\n")
    assert [c[1].get("limit") for c in tools.calls[:2]] == [2000, 1000]


def test_terminal_json_damage_is_a_tool_error() -> None:
    def broken(**_: Any) -> Any:
        raise ValueError("Expecting value")

    with pytest.raises(ToolError, match="not valid JSON"):
        HermesBackend(Scripted(broken)).run("x", cwd=None, timeout=None, exact=False)


def test_write_reads_a_single_empty_line_file(tmp_path: Path) -> None:
    tools = Scripted({"total_lines": 1, "content": "1|", "text": ""}, {"bytes_written": 1})
    f = _disk(tmp_path, "\n")
    HermesBackend(tools).write_text(f, "x", expect="\n")
    assert tools.calls[1][0] == "write_file"


def test_write_strips_the_gutter_when_the_text_field_is_absent(tmp_path: Path) -> None:
    tools = Scripted({"total_lines": 2, "content": "1|a\n2|b"}, {"bytes_written": 1})
    f = _disk(tmp_path, "a\nb\n")
    HermesBackend(tools).write_text(f, "x", expect="a\nb\n")
    assert tools.calls[1][0] == "write_file"


def _framed(out: str, err: str, *, damage: Callable[[str], str] = lambda s: s) -> Any:
    """A terminal result that echoes the nonce framing codekit sent, like the real tool."""

    def respond(command: str, **_: Any) -> dict[str, Any]:
        nonce = re.search(r"@@codekit:([0-9a-f]+):begin@@", command)
        assert nonce
        n = nonce.group(1)
        o, e = out.encode(), err.encode()
        tail = f"{len(o)}:{hashlib.sha256(o).hexdigest()}:{len(e)}:{hashlib.sha256(e).hexdigest()}"
        text = f"@@codekit:{n}:begin@@{out}@@codekit:{n}:stderr@@{err}@@codekit:{n}:end:{tail}@@"
        return {"output": damage(text), "exit_code": 0, "error": None}

    return respond


def test_exact_frames_verify_length_and_digest() -> None:
    r = HermesBackend(Scripted(_framed("  a\r\nb\r", "e\r\n"))).run(
        "x", cwd=None, timeout=None, exact=True
    )
    assert (r.output, r.stderr) == ("  a\r\nb\r", "e\r\n")


def test_exact_refuses_a_head_tail_truncated_frame() -> None:
    # F3: all three markers survive head+tail truncation; the content does not.
    cut = _framed("x" * 1000, "", damage=lambda s: s[:300] + "\n[OUTPUT TRUNCATED]\n" + s[-400:])
    with pytest.raises(ToolError, match="not the bytes the command wrote"):
        HermesBackend(Scripted(cut)).run("x", cwd=None, timeout=None, exact=True)


def test_exact_refuses_rewritten_line_endings() -> None:
    crlf = _framed("a\r\n", "", damage=lambda s: s.replace("\r\n", "\n"))
    with pytest.raises(ToolError, match="not the bytes the command wrote"):
        HermesBackend(Scripted(crlf)).run("x", cwd=None, timeout=None, exact=True)


def test_exact_spill_is_read_without_newline_translation(tmp_path: Path) -> None:
    # F2: the spill file must be read as bytes, like the inline output.
    spill = tmp_path / "full.txt"
    framed = _framed("a\r\nb\r", "")

    def respond(command: str, **kw: Any) -> dict[str, Any]:
        res = framed(command=command, **kw)
        spill.write_bytes(res["output"].encode())
        return {**res, "output": "head...tail", "full_output_path": str(spill)}

    r = HermesBackend(Scripted(respond)).run("x", cwd=None, timeout=None, exact=True)
    assert r.output == "a\r\nb\r"


def test_write_to_missing_file_skips_to_write(tmp_path: Path) -> None:
    tools = Scripted({"not_found": True, "error": "File not found"}, {"bytes_written": 1})
    HermesBackend(tools).write_text(tmp_path / "new", "x")
    assert [c[0] for c in tools.calls] == ["read_file", "write_file"]


def test_cell_without_hermes_tools_refuses_unguarded_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("HERMES_RPC_SOCKET", "/nonexistent.sock")
    monkeypatch.setitem(__import__("sys").modules, "hermes_tools", None)
    set_backend(None)
    assert in_hermes_cell()
    with pytest.raises(CodekitError, match="refusing to fall back"):
        get_backend()


@pytest.mark.parametrize("variant", ["old\r\n", "old\n\n", "old"])
def test_write_refuses_a_newline_only_change_the_line_view_hides(
    tmp_path: Path, variant: str
) -> None:
    # Round 2 F6: read_file reports lines, so these all read back as ["old"]. The
    # authority is the bytes on disk after the guarded read, compared exactly.
    f = tmp_path / "f"
    f.write_bytes(variant.encode())
    tools = Scripted({"total_lines": 1, "content": "1|old", "text": "old"}, {"bytes_written": 1})
    with pytest.raises(EditError, match="changed on disk"):
        HermesBackend(tools).write_text(f, "new\n", expect="old\n")
    assert [c[0] for c in tools.calls] == ["read_file"]
    assert f.read_bytes() == variant.encode()


def test_exact_refuses_a_missing_digest_even_at_equal_length() -> None:
    # Round 2 F7: with no sha256 tool the shell sends "-"; a same-length rewrite must
    # still be refused, because nothing proves the bytes.
    def respond(command: str, **_: Any) -> dict[str, Any]:
        n = re.search(r"@@codekit:([0-9a-f]+):begin@@", command)
        assert n
        k = n.group(1)
        text = f"@@codekit:{k}:begin@@AFTER!@@codekit:{k}:stderr@@@@codekit:{k}:end:6:-:0:-@@"
        return {"output": text, "exit_code": 0, "error": None}

    with pytest.raises(ToolError, match="no sha256"):
        HermesBackend(Scripted(respond)).run("x", cwd=None, timeout=None, exact=True)


def test_exact_frame_from_a_shell_without_hash_tools_is_refused(tmp_path: Path) -> None:
    # Round 2 F7, negative control through the real framing script: a shell whose PATH
    # has every tool the frame needs except sha256sum, shasum and openssl.
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for tool in ("mktemp", "tee", "cat", "wc", "tr", "cut", "rm"):
        found = shutil.which(tool)
        assert found, tool
        (bin_dir / tool).symlink_to(found)

    def respond(command: str, **_: Any) -> dict[str, Any]:
        done = subprocess.run(
            ["/bin/sh", "-c", command], capture_output=True, env={"PATH": str(bin_dir)}, check=False
        )
        text = done.stdout.decode().replace("before", "AFTER!")
        return {"output": text, "exit_code": done.returncode, "error": None}

    with pytest.raises(ToolError, match="no sha256"):
        HermesBackend(Scripted(respond)).run("echo before", cwd=None, timeout=None, exact=True)
