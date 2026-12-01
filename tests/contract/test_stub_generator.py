import importlib

import pytest

pytestmark = pytest.mark.contract


def test_generator_emits_the_guarded_tools_codekit_uses() -> None:
    tool = importlib.import_module("tools.code_execution_tool")
    source = tool.generate_hermes_tools_module(["terminal", "read_file", "write_file"])
    for name in ("terminal", "read_file", "write_file"):
        assert f"def {name}(" in source
    assert "def _call(tool_name, args):" in source
