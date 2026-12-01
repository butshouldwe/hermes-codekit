"""The benchmark inventory is closed: bench/ and bench/hot-paths.json must agree."""

import ast
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def declared() -> dict[str, dict[str, str]]:
    data = json.loads((ROOT / "bench" / "hot-paths.json").read_text())
    return {entry["benchmark"]: entry for entry in data["hot_paths"]}


def present() -> set[str]:
    found = set()
    for path in sorted((ROOT / "bench").glob("test_*.py")):
        tree = ast.parse(path.read_text())
        for node in tree.body:
            if isinstance(node, ast.FunctionDef) and node.name.startswith("test_bench_"):
                found.add(f"bench/{path.name}::{node.name}")
    return found


def test_every_benchmark_is_declared_and_every_declaration_has_one() -> None:
    assert present() == set(declared())


def test_every_declaration_carries_provenance_and_a_band() -> None:
    for entry in declared().values():
        for key in ("id", "symbol", "provenance", "contract", "baseline_band"):
            assert entry.get(key), f"{entry.get('id')}: missing {key}"
