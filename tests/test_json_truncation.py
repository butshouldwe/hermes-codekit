"""Synthetic cuts matching the Hermes tool result format, without a Hermes dependency."""

import json
from collections.abc import Callable
from typing import Any

import pytest

from codekit.data import iter_jsonl, loads_json, loads_json_stream
from codekit.errors import JsonError


def _cut(text: str, unit: str) -> tuple[str, str]:
    # Same cap and 40/60 split as the terminal tool. Contract tests call Hermes itself.
    assert len(text) > 20_000
    notice = f"\n\n... [OUTPUT TRUNCATED - {len(text) - 20_000:,} {unit} "
    notice += f"omitted out of {len(text):,} total] ...\n\n"
    return text[:8_000] + notice + text[-12_000:], notice


@pytest.mark.parametrize("parse", [loads_json, loads_json_stream])
@pytest.mark.parametrize(
    ("text", "unit", "index"),
    [
        pytest.param(json.dumps({"msg": "x" * 30_000}), "chars", 0, id="string-value"),
        pytest.param(json.dumps([{"row": "x" * 11_000}] * 6), "chars", 0, id="list-rows"),
        pytest.param(json.dumps({"k" * 30_000: 1}), "chars", 0, id="object-key"),
        pytest.param(json.dumps("x" * 30_000), "bytes", 0, id="byte-notice"),
        pytest.param("[1," + " " * 30_000 + "2]", "chars", 0, id="between-tokens"),
        pytest.param('{}\n"a"\n' + "\n" * 30_000 + "{}\n", "chars", 2, id="between-lines"),
    ],
)
def test_names_hermes_cut_instead_of_parsing_partial_output(
    parse: Callable[[str | bytes], Any], text: str, unit: str, index: int
) -> None:
    cut, notice = _cut(text, unit)
    # Bytes and BOM must not change text-relative positions.
    raw = ("\ufeff" + cut).encode() if unit == "bytes" else cut
    with pytest.raises(JsonError, match="Hermes truncated output") as info:
        parse(raw)
    err = info.value
    assert err.pos == err.doc.index(notice) + 2  # The first dot of the notice line.
    assert err.doc == (raw.decode() if isinstance(raw, bytes) else raw)
    assert err.document == (index if parse is loads_json_stream else None)
    assert f"{len(text) - 20_000:,} {unit} omitted out of {len(text):,} total" in err.reason
    assert "rerun" in err.reason and "smaller batches" in err.reason
    assert "x" * 41 not in str(err) and "k" * 41 not in str(err)


@pytest.mark.parametrize("parse", [loads_json, loads_json_stream])
@pytest.mark.parametrize("as_bytes", [False, True])
@pytest.mark.parametrize("bom", ["", "\ufeff"])
@pytest.mark.parametrize("kind", ["escaped-notice", "notice-words", "raw-controls"])
def test_preserves_uncut_json(
    parse: Callable[[str | bytes], Any], as_bytes: bool, bom: str, kind: str
) -> None:
    _, notice = _cut('"' + "x" * 30_000 + '"', "chars")
    match kind:
        case "escaped-notice":
            value, text = notice, json.dumps(notice)
        case "notice-words":
            value = notice.strip("\n")
            text = f'"{value}"'
        case _:
            value = "line\twith\nraw controls é"
            text = f'"{value}"'
    raw = bom + text
    assert parse(raw.encode() if as_bytes else raw) == (
        [value] if parse is loads_json_stream else value
    )


def test_iter_jsonl_keeps_physical_line_error_for_raw_notice() -> None:
    _, notice = _cut('"' + "x" * 30_000 + '"', "chars")
    with pytest.raises(JsonError, match="JSONL line 1: expected one physical line"):
        list(iter_jsonl([f'"{notice}"']))
    assert list(iter_jsonl([json.dumps(notice) + "\n"])) == [notice]
