import pytest

from codekit.backend import LocalBackend
from codekit.errors import CommandError, ToolError
from codekit.run import run, to_command


def test_local_run_separates_streams_and_exit_code() -> None:
    r = run("printf out; printf err >&2; exit 3")
    assert (r.returncode, r.output, r.stderr, r.backend) == (3, "out", "err", "local")
    assert not r.ok


def test_sequence_commands_are_quoted_word_by_word() -> None:
    assert run(["printf", "%s|", "a b", "$HOME"]).output == "a b|$HOME|"
    assert to_command(["echo", "it's"]) == "echo 'it'\"'\"'s'"


def test_empty_sequence_is_rejected() -> None:
    with pytest.raises(ValueError):
        to_command([])


def test_check_raises_typed_error_with_result() -> None:
    with pytest.raises(CommandError) as info:
        run("echo nope >&2; exit 7", check=True)
    assert info.value.result.returncode == 7
    assert "nope" in str(info.value)


def test_timeout_is_reported_not_raised() -> None:
    r = run("sleep 5", timeout=0.2, backend=LocalBackend())
    assert r.timed_out and r.returncode == 124 and not r.ok


def test_cwd_is_honoured(tmp_path: pytest.TempPathFactory) -> None:
    assert run("pwd", cwd=str(tmp_path)).output.strip() == str(tmp_path)


def test_local_exact_run_keeps_carriage_returns() -> None:
    # F5: no universal-newline translation on either stream.
    r = run("printf 'a\\r\\nb\\r'; printf 'e\\r\\n' >&2", exact=True, backend=LocalBackend())
    assert (r.output, r.stderr) == ("a\r\nb\r", "e\r\n")


def test_local_timeout_output_keeps_carriage_returns() -> None:
    r = run("printf 'p\\r\\n'; sleep 5", timeout=0.5, exact=True, backend=LocalBackend())
    assert r.timed_out and r.output == "p\r\n"


def test_local_exact_run_refuses_non_utf8() -> None:
    with pytest.raises(ToolError, match="UTF-8"):
        run("printf '\\377'", exact=True, backend=LocalBackend())


def test_json_helper_parses_output() -> None:
    assert run("""printf '{"a": [1, 2]}'""").json() == {"a": [1, 2]}
