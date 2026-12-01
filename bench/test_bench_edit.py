"""Edit hot path (see bench/hot-paths.json)."""

from __future__ import annotations

import time

import pytest
from pytest_codspeed import BenchmarkFixture

from bench.fixtures import edit_pairs, source_file
from codekit.edit import apply_replacements

TEXT = source_file()
PAIRS = edit_pairs()


@pytest.mark.benchmark
def test_bench_anchored_edit_large_file(benchmark: BenchmarkFixture) -> None:
    result = benchmark(apply_replacements, TEXT, PAIRS)
    assert result.count("# unique") == 20


def test_negative_control_edit_scales_with_file_size() -> None:
    """A 20x larger file cannot be edited faster than the small one."""
    small, large = source_file(5000), source_file(100_000)
    pairs = edit_pairs(20)

    def best(text: str) -> float:
        runs = []
        for _ in range(5):
            start = time.perf_counter()
            apply_replacements(text, pairs)
            runs.append(time.perf_counter() - start)
        return min(runs)

    assert best(large) > 3 * best(small)
