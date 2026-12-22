"""codekit over the real Hermes RPC: return shapes, guards, budget, read-before-write."""

from __future__ import annotations

import json
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from codekit.edit import EditLintWarning, replace_once
from codekit.errors import BudgetExhaustedError, CommandError, EditError, ToolError
from codekit.git import Git
from codekit.run import run

from .conftest import Rpc

pytestmark = pytest.mark.contract


def test_plain_run_merges_streams_like_the_terminal_tool(rpc: Rpc) -> None:
    r = run("printf 'a\\n'; echo err >&2; exit 3")
    assert (r.returncode, r.output, r.stderr, r.backend) == (3, "a\nerr", None, "hermes")
    assert [e["tool"] for e in rpc.log] == ["terminal"]


def test_exact_run_keeps_whitespace_and_splits_stderr(rpc: Rpc) -> None:
    plain = run("printf '  lead\\n\\n'")
    assert plain.output == "lead"  # the tool strips surrounding whitespace
    r = run("printf '  lead\\n\\n'; echo oops >&2; exit 4", exact=True)
    assert (r.output, r.stderr, r.returncode) == ("  lead\n\n", "oops\n", 4)


def test_exact_run_survives_exit_inside_the_command(rpc: Rpc) -> None:
    r = run("printf x; exit 5", exact=True)
    assert (r.output, r.returncode) == ("x", 5)


def test_nul_bytes_survive_the_rpc(rpc: Rpc) -> None:
    assert run("printf 'a\\0b\\0'", exact=True).output == "a\0b\0"


def test_timeout_shape(rpc: Rpc) -> None:
    r = run("printf 'partial\\\\n'; sleep 5", timeout=1, exact=True)
    assert r.timed_out and r.returncode == 124 and r.output == "partial\\n"
    with pytest.raises(CommandError, match="timed out"):
        r.check()
    plain = run("sleep 5", timeout=1)
    assert plain.timed_out and plain.output == ""
    assert not run("exit 124").timed_out  # a command's own 124 is not a timeout


@pytest.mark.parametrize("exact", [False, True])
def test_pre_tool_call_hook_still_guards_codekit_run(
    rpc_factory: Callable[..., Rpc], exact: bool
) -> None:
    rpc = rpc_factory()
    seen: list[str] = []

    def guard(tool_name: str = "", args: dict[str, Any] | None = None, **_: Any) -> Any:
        command = str((args or {}).get("command", ""))
        seen.append(command)
        if tool_name == "terminal" and "CODEKIT_BLOCK_ME" in command:
            return {"action": "block", "message": "blocked by codekit contract hook"}
        return None

    rpc_factory.add_hook(guard)  # type: ignore[attr-defined]
    with pytest.raises(ToolError, match="blocked by codekit contract hook"):
        run("echo CODEKIT_BLOCK_ME", exact=exact)
    assert run("echo fine", exact=exact).output.strip() == "fine"
    assert len(seen) == 2 and rpc.log[0]["error"] == "blocked by codekit contract hook"


def test_budget_exhaustion_is_typed(rpc_factory: Callable[..., Rpc]) -> None:
    rpc_factory(max_tool_calls=2)
    run("true")
    run("true")
    with pytest.raises(BudgetExhaustedError):
        run("true")


def test_raw_write_to_an_unread_file_is_refused(rpc: Rpc, tmp_path: Path) -> None:
    f = tmp_path / "pre.txt"
    f.write_text("old\n")
    res = rpc.tools.write_file(str(f), "new\n")
    assert "error" in res and f.read_text() == "old\n"


def test_replace_once_overwrites_through_the_guarded_write(rpc: Rpc, tmp_path: Path) -> None:
    f = tmp_path / "big.txt"
    f.write_text("".join(f"line {i}\n" for i in range(4500)) + "TARGET\n")
    res = replace_once(f, [("TARGET", "DONE")])
    assert res.changed and f.read_text().endswith("line 4499\nDONE\n")
    tools = [e["tool"] for e in rpc.log]
    assert tools == ["read_file", "read_file", "read_file", "write_file"]


def test_replace_once_reports_python_lint_from_write_file(rpc: Rpc, tmp_path: Path) -> None:
    f = tmp_path / "settings.py"
    f.write_text("enabled = True\n")
    with pytest.warns(EditLintWarning, match=r"settings\.py.*SyntaxError") as seen:
        broken = replace_once(f, [("True", "(")])
    assert len(seen) == 1
    assert f.read_text() == "enabled = (\n"
    assert broken.lint is not None and broken.lint["status"] == "error"

    repaired = replace_once(f, [("(", "False")])
    assert f.read_text() == "enabled = False\n"
    assert repaired.lint is not None and repaired.lint["status"] == "ok"
    assert [entry["tool"] for entry in rpc.log] == ["read_file", "write_file"] * 2


def test_replace_once_keeps_the_json_prewrite_refusal(rpc: Rpc, tmp_path: Path) -> None:
    f = tmp_path / "settings.json"
    initial = b'{"enabled": true}\n'
    f.write_bytes(initial)
    with pytest.raises(ToolError, match=r"fails \.json syntax validation"):
        replace_once(f, [("true", "")])
    assert f.read_bytes() == initial


def test_replace_once_keeps_metadata_from_a_result_hook(
    rpc_factory: Callable[..., Rpc], tmp_path: Path
) -> None:
    rpc_factory()
    f = tmp_path / "settings.txt"
    f.write_text("old\n")
    diagnostic = "ERROR [1:1] sample diagnostic\n"
    context = {"count": 0, "details": ["example", None]}

    def hook(tool_name: str = "", result: Any = None, **_: Any) -> str | None:
        if tool_name != "write_file" or not isinstance(result, str):
            return None
        data = json.loads(result)
        data.update(lsp_diagnostics=diagnostic, warning="sample note", example=context)
        return json.dumps(data)

    rpc_factory.add_hook(hook, "transform_tool_result")  # type: ignore[attr-defined]
    with pytest.warns(EditLintWarning, match="sample diagnostic"):
        result = replace_once(f, [("old", "new")])
    assert result.diagnostics == diagnostic
    assert result.warning == "sample note"
    assert result.extra["example"] == context
    assert result.extra["bytes_written"] == 4


def test_write_safe_root_still_applies_to_codekit_edits(
    rpc: Rpc, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    f = tmp_path / "guarded.txt"
    f.write_text("old\n")
    monkeypatch.setenv("HERMES_WRITE_SAFE_ROOT", str(tmp_path / "elsewhere"))
    with pytest.raises(ToolError, match="HERMES_WRITE_SAFE_ROOT"):
        replace_once(f, [("old", "new")])
    assert f.read_text() == "old\n"


def test_concurrent_edit_before_the_guarded_read_is_not_overwritten(
    rpc_factory: Callable[..., Rpc], tmp_path: Path
) -> None:
    # F1: another writer lands after replace_once's snapshot but before the guarded read.
    rpc_factory()
    f = tmp_path / "race.txt"
    f.write_text("old\n")

    def writer(tool_name: str = "", args: dict[str, Any] | None = None, **_: Any) -> Any:
        if tool_name == "read_file":
            f.write_text("concurrent writer\n")
        return None

    rpc_factory.add_hook(writer)  # type: ignore[attr-defined]
    with pytest.raises(EditError, match="changed on disk"):
        replace_once(f, [("old", "new")])
    assert f.read_text() == "concurrent writer\n"


@pytest.mark.parametrize("variant", ["old\r\n", "old\n\n", "old"])
def test_newline_only_change_before_the_guarded_read_is_not_overwritten(
    rpc_factory: Callable[..., Rpc], tmp_path: Path, variant: str
) -> None:
    # Round 2 F6: the real read_file shows each variant as the line "old", so only a byte
    # comparison after the guarded read can see the change.
    rpc_factory()
    f = tmp_path / "race.txt"
    f.write_text("old\n")

    def writer(tool_name: str = "", args: dict[str, Any] | None = None, **_: Any) -> Any:
        if tool_name == "read_file":
            f.write_bytes(variant.encode())
        return None

    rpc_factory.add_hook(writer)  # type: ignore[attr-defined]
    with pytest.raises(EditError, match="changed on disk"):
        replace_once(f, [("old", "new")])
    assert f.read_bytes() == variant.encode()


def test_exact_run_is_complete_or_refused_for_large_output(rpc: Rpc) -> None:
    # F3: head+tail truncation keeps every marker; exact mode must notice the gap.
    try:
        r = run("python3 -c 'print(\"x\" * 200000)'", exact=True)
    except ToolError as exc:
        assert "not the bytes the command wrote" in str(exc) or "framing lost" in str(exc)
    else:
        assert r.output == "x" * 200000 + "\n"


def test_exact_run_keeps_carriage_returns_or_refuses(rpc: Rpc) -> None:
    try:
        r = run("printf 'a\\r\\nb\\r'; printf 'e\\r\\n' >&2", exact=True)
    except ToolError as exc:
        assert "not the bytes the command wrote" in str(exc)
    else:
        assert (r.output, r.stderr) == ("a\r\nb\r", "e\r\n")


def test_replace_once_on_a_file_larger_than_one_read_budget(rpc: Rpc, tmp_path: Path) -> None:
    # F4: 1,501 lines of 150 chars (about 226 KB) exceeds the 100,000-char read budget.
    f = tmp_path / "wide.txt"
    f.write_text("".join(f"{i:05d}" + "y" * 145 + "\n" for i in range(1500)) + "TARGET\n")
    res = replace_once(f, [("TARGET", "DONE")])
    assert res.changed and f.read_text().endswith("y\nDONE\n")


@pytest.mark.parametrize(
    "body",
    ["", "\n", "TOKEN", "a\r\nTOKEN\r\n", "a\rTOKEN\n", "x\n\n\nTOKEN\n\n", "\ttab TOKEN \n"],
)
def test_replace_once_round_trips_awkward_files(rpc: Rpc, tmp_path: Path, body: str) -> None:
    # The guarded read reports lines; the snapshot check must not refuse an unchanged file.
    f = tmp_path / "shape.txt"
    f.write_bytes(body.encode())
    if "TOKEN" not in body:
        f.write_bytes((body + "TOKEN").encode())
        body += "TOKEN"
    assert replace_once(f, [("TOKEN", "DONE")]).changed
    assert f.read_bytes() == body.replace("TOKEN", "DONE").encode()


def _deflate(tool_name: str = "", result: Any = None, **_: Any) -> Any:
    """A context deflater like the fleet's lean-context: head+tail of big string fields."""
    if tool_name not in ("read_file", "terminal") or not isinstance(result, str):
        return None
    try:
        data = json.loads(result)
    except ValueError:
        return None
    changed = False
    for key, value in list(data.items()) if isinstance(data, dict) else []:
        if isinstance(value, str) and len(value) > 8000:
            data[key] = value[:5000] + "\n\n[deflated: kept head+tail]\n\n" + value[-2000:]
            changed = True
    return json.dumps(data) if changed else None


def test_exact_run_refuses_output_a_result_hook_deflated(
    rpc_factory: Callable[..., Rpc],
) -> None:
    rpc_factory()
    rpc_factory.add_hook(_deflate, "transform_tool_result")  # type: ignore[attr-defined]
    assert run("seq 1 3", exact=True).output == "1\n2\n3\n"
    with pytest.raises(ToolError, match="not the bytes the command wrote"):
        run("seq 1 5000", exact=True)


def test_replace_once_pages_around_a_result_hook_that_deflates_reads(
    rpc_factory: Callable[..., Rpc], tmp_path: Path
) -> None:
    rpc = rpc_factory()
    rpc_factory.add_hook(_deflate, "transform_tool_result")  # type: ignore[attr-defined]
    f = tmp_path / "wide.txt"
    f.write_text("".join(f"{i:05d}" + "y" * 145 + "\n" for i in range(300)) + "TARGET\n")
    res = replace_once(f, [("TARGET", "DONE")])
    assert res.changed and f.read_text().endswith("y\nDONE\n")
    assert [e["tool"] for e in rpc.log][-1] == "write_file"


def test_git_through_the_rpc(rpc: Rpc, tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], check=True)
    (repo / "a b.txt").write_text("x\n")
    entries = Git(repo).status()
    assert [(e.index, e.worktree, e.path) for e in entries] == [("?", "?", "a b.txt")]
    assert rpc.log and all(e["tool"] == "terminal" for e in rpc.log)
