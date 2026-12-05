from collections.abc import Iterator

import pytest

from codekit import data
from codekit.errors import JsonError


def test_iter_jsonl_is_lazy() -> None:
    def lines() -> Iterator[str]:
        yield '{"value": [true, null]}\r\n'
        yield '"last"'
        pytest.fail("iterator read ahead")

    records = data.iter_jsonl(lines())
    assert next(records) == {"value": [True, None]}
    assert next(records) == "last"


@pytest.mark.parametrize("bad", ["\n", "{} []\n", "{\n}\n", "{bad}\n"])
def test_iter_jsonl_reports_the_source_line(bad: str) -> None:
    records = data.iter_jsonl(["42\n", bad, "null\n"])
    assert next(records) == 42
    with pytest.raises(JsonError, match=r"^JSONL line 2:"):
        next(records)


def test_iter_jsonl_empty_input() -> None:
    assert list(data.iter_jsonl([])) == []
