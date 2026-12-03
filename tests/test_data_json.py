"""JSON from command and tool output: the shapes that failed in mined cells.

The mined corpus (2026-11-02 to 2026-12-02, 14,198 cells) had 99 ``JSONDecodeError``
failures: raw control characters in strings (33), empty or non-JSON input (26) and a
second document after the first (23).
"""

import json
import random
import sys

import pytest

from codekit.data import loads_json, loads_json_stream
from codekit.errors import CodekitError, JsonError
from codekit.run import run


def test_raw_control_characters_and_bom_parse() -> None:
    text = '{"msg": "line one\nline\ttwo"}'  # a raw newline and tab inside the string
    with pytest.raises(json.JSONDecodeError):
        json.loads(text)
    assert loads_json(text) == {"msg": "line one\nline\ttwo"}
    assert loads_json(b"\xef\xbb\xbf" + text.encode()) == {"msg": "line one\nline\ttwo"}


def test_json_lines_is_refused_by_loads_json_and_read_by_the_stream() -> None:
    text = '{"n": 1}\n{"n": 2}\n'
    with pytest.raises(JsonError) as info:
        loads_json(text)
    assert "second JSON document starts at line 2" in str(info.value)
    assert "loads_json_stream" in str(info.value)
    assert (info.value.lineno, info.value.colno) == (2, 1)
    assert loads_json_stream(text) == [{"n": 1}, {"n": 2}]


def test_trailing_scalar_is_not_dropped() -> None:
    with pytest.raises(JsonError, match="second JSON document"):
        loads_json("1 2")
    assert loads_json("  [1, 2]\n\n") == [1, 2]


def test_pretty_printed_stream_reads_every_document() -> None:
    text = json.dumps({"a": [1, 2]}, indent=2) + "\n" + json.dumps({"b": None}, indent=2)
    assert loads_json_stream(text) == [{"a": [1, 2]}, {"b": None}]


@pytest.mark.parametrize("text", ["", "  \n", "\ufeff"])
def test_empty_input_names_the_cause(text: str) -> None:
    with pytest.raises(JsonError, match="input is empty"):
        loads_json(text)
    assert loads_json_stream(text) == []


def test_text_before_the_json_is_refused_with_an_excerpt() -> None:
    with pytest.raises(JsonError) as info:
        loads_json('warning: cache miss\n{"ok": true}')
    message = str(info.value)
    assert "does not start with JSON" in message
    assert "'warning: cache miss" in message
    assert "exact=True" in message


def test_stream_names_the_bad_document() -> None:
    with pytest.raises(JsonError) as info:
        loads_json_stream('{"a": 1}\n{"a": }\n')
    assert info.value.document == 1
    assert str(info.value).startswith("document 1: Expecting value")


def test_stream_requires_whitespace_between_documents() -> None:
    with pytest.raises(JsonError) as info:
        loads_json_stream("{}{}")
    assert info.value.document == 1
    assert "no whitespace before it" in str(info.value)


def test_error_is_a_json_decode_error_and_a_codekit_error() -> None:
    for text in ("", "[1] [2]"):
        with pytest.raises(json.JSONDecodeError) as info:
            loads_json(text)
        assert isinstance(info.value, CodekitError)
        assert isinstance(info.value, ValueError)


def test_excerpt_is_bounded() -> None:
    secret_tail = "x" * 10_000
    with pytest.raises(JsonError) as info:
        loads_json("{} " + secret_tail)
    assert len(str(info.value)) < 250


def test_differential_against_json_loads() -> None:
    rng = random.Random(20261203)
    atoms: list[object] = [None, True, False, 0, -1, 2.5, "", "a b", "\u00e9"]
    for _ in range(500):
        doc: object = rng.choice(atoms)
        for _ in range(rng.randrange(4)):
            doc = [doc, rng.choice(atoms)] if rng.random() < 0.5 else {"k": doc}
        text = json.dumps(doc, indent=rng.choice([None, 2]))
        assert loads_json(text) == json.loads(text)
        lines = [json.dumps(rng.choice(atoms)) for _ in range(rng.randrange(1, 5))]
        assert loads_json_stream("\n".join(lines)) == [json.loads(x) for x in lines]


def test_run_result_json_and_stream() -> None:
    assert run("""printf '{"a": 1}\\n{"a": 2}\\n'""").json_stream() == [{"a": 1}, {"a": 2}]
    with pytest.raises(JsonError, match="input is empty"):
        run("true").json()


@pytest.mark.parametrize("ws", ["\u00a0", "\u2028", "\u3000", "\f", "\v"])
def test_only_json_whitespace_is_skipped(ws: str) -> None:
    for text in (ws + "null", "null" + ws, "1" + ws + "2"):
        with pytest.raises(json.JSONDecodeError):
            json.loads(text, strict=False)
        with pytest.raises(JsonError):
            loads_json(text)
        with pytest.raises(JsonError):
            loads_json_stream(text)


def test_bom_keeps_positions_in_the_callers_text() -> None:
    text = '\ufeff{"a":}'
    for parse in (loads_json, loads_json_stream):
        with pytest.raises(JsonError) as info:
            parse(text)
        assert (info.value.pos, info.value.lineno, info.value.colno) == (6, 1, 7)
        assert info.value.doc == text


def test_every_failure_is_a_json_error() -> None:
    limit = sys.get_int_max_str_digits()
    sys.set_int_max_str_digits(4300)
    try:
        cases: list[str | bytes] = [b"[1, \xff]", "1" * 5000, "[" * 200_000 + "]" * 200_000]
        for text in cases:
            for parse in (loads_json, loads_json_stream):
                with pytest.raises(JsonError):
                    parse(text)
    finally:
        sys.set_int_max_str_digits(limit)
    with pytest.raises(JsonError, match="not UTF-8 at byte 4") as info:
        loads_json(b"[1, \xff]")
    assert info.value.pos == 4


@pytest.mark.parametrize(
    ("text", "index"),
    [("1e+", 0), ("{}\n1e+", 1), ("{}\n1.", 1), ("01", 0), ("-01", 0), ("{}\n-1e+", 1)],
)
def test_a_malformed_number_is_its_own_document(text: str, index: int) -> None:
    with pytest.raises(JsonError, match="malformed number") as info:
        loads_json_stream(text)
    assert info.value.document == index
    if index == 0:
        with pytest.raises(JsonError, match="malformed number"):
            loads_json(text)


def test_trailing_text_is_not_called_a_document() -> None:
    with pytest.raises(JsonError) as info:
        loads_json("{} warning")
    assert "trailing text after the JSON document at line 1" in str(info.value)
    assert "loads_json_stream" not in str(info.value)


@pytest.mark.parametrize(
    ("raw", "index"),
    [
        (b"\xff", 0),
        (b'{}\n"\xff"', 1),
        (b"[1]\n[2]\n12\xff", 2),
        (b"[1] \xff", 1),
        (b"1e+\xff", 0),
        (b"{}\n-1e+\xff", 1),
        (b"-01\xff", 0),
        (b"{}\xff", 1),
        (b"true\xff", 1),
        (b"12\xff", 0),
        (b'\xef\xbb\xbf{}\n"\xff"', 1),
    ],
)
def test_invalid_utf8_names_its_document(raw: bytes, index: int) -> None:
    with pytest.raises(JsonError, match=f"^document {index}: input is not UTF-8") as info:
        loads_json_stream(raw)
    assert info.value.document == index


def test_invalid_utf8_position_indexes_the_decoded_text() -> None:
    with pytest.raises(JsonError) as info:
        loads_json_stream(b'{}\n"\xe9\xff"')
    assert (info.value.document, info.value.pos, info.value.lineno, info.value.colno) == (
        1,
        4,
        2,
        2,
    )
    assert info.value.doc == '{}\n"\ufffd\ufffd"'
