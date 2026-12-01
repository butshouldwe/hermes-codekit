"""Parser hot paths (see bench/hot-paths.json)."""

from __future__ import annotations

import time
from collections.abc import Callable

import pytest
from pytest_codspeed import BenchmarkFixture

from bench.fixtures import config_doc, skill_doc
from codekit.data import load_yaml, parse_frontmatter

SKILL = skill_doc()
CONFIG = config_doc()


@pytest.mark.benchmark
def test_bench_frontmatter_skill_doc(benchmark: BenchmarkFixture) -> None:
    result = benchmark(parse_frontmatter, SKILL)
    assert result.meta["name"] == "example-skill"


@pytest.mark.benchmark
def test_bench_yaml_config_doc(benchmark: BenchmarkFixture) -> None:
    result = benchmark(load_yaml, CONFIG)
    assert len(result["services"]) == 40


def _best(fn: Callable[[], object], repeats: int = 5) -> float:
    times = []
    for _ in range(repeats):
        start = time.perf_counter()
        fn()
        times.append(time.perf_counter() - start)
    return min(times)


def test_negative_control_parser_scales_with_input() -> None:
    """A 50x larger config cannot parse faster than the small one.

    If this fails, the benchmarks above measure loop overhead, not parsing.
    """
    small, large = config_doc(4), config_doc(200)
    assert _best(lambda: load_yaml(large)) > 5 * _best(lambda: load_yaml(small))
