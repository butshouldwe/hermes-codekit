import pytest

from codekit.compat import json_parse, retry, shell_quote


def test_json_parse_accepts_bom_and_raw_control_characters() -> None:
    assert json_parse('\ufeff{"a": "x\ty"}') == {"a": "x\ty"}


def test_shell_quote_makes_one_word() -> None:
    assert shell_quote("a b'c") == "'a b'\"'\"'c'"


def test_retry_returns_first_success() -> None:
    calls: list[int] = []

    def flaky() -> str:
        calls.append(1)
        if len(calls) < 3:
            raise OSError("transient")
        return "ok"

    assert retry(flaky, max_attempts=3, delay=0) == "ok"
    assert len(calls) == 3


def test_retry_reraises_last_error() -> None:
    def boom() -> None:
        raise OSError("still down")

    with pytest.raises(OSError, match="still down"):
        retry(boom, max_attempts=2, delay=0)


def test_retry_rejects_zero_attempts() -> None:
    with pytest.raises(ValueError):
        retry(lambda: 1, max_attempts=0)
