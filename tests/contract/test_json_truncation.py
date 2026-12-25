"""Keep the JSON guard in step with the notice built by Hermes itself."""

import importlib
import importlib.util
import json
from collections.abc import Callable
from typing import Any

import pytest

from codekit.data import loads_json, loads_json_stream
from codekit.errors import JsonError

pytestmark = pytest.mark.contract


@pytest.mark.parametrize("parse", [loads_json, loads_json_stream])
@pytest.mark.parametrize("source", ["terminal", "execute_code", "mcp"])
def test_refuses_the_real_hermes_notice(parse: Callable[[str | bytes], Any], source: str) -> None:
    # Hermes moved the same producer to tools.results. The pinned CI image predates the move.
    module = "tools.results"
    if importlib.util.find_spec(module) is None:
        module = "tools.tool_output_truncate"
    results = importlib.import_module(module)
    text = json.dumps({"value": "x" * 30_000})
    limit = 20_000
    removed = len(text) - limit
    if source == "execute_code":
        unit = "bytes"
        notice = results.truncation_notice(removed, len(text), unit=unit)
        cut = text[:8_000] + notice + text[-12_000:]
    else:
        unit = "chars"
        cut = (
            results.truncate_head_tail(text, limit, label="MCP RESULT")
            if source == "mcp"
            else results.truncate_head_tail(text, limit)
        )
    with pytest.raises(JsonError, match="Hermes truncated output") as info:
        parse(cut)
    assert f"{removed:,} {unit} omitted out of {len(text):,} total" in info.value.reason
    assert cut[info.value.pos : info.value.pos + 3] == "..."
