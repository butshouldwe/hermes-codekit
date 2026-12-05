"""In-memory hot paths for line iteration and streamed file digests."""

from __future__ import annotations

from io import BytesIO

import pytest
from pytest_codspeed import BenchmarkFixture

from codekit.data import JsonValue, iter_jsonl
from codekit.files import _stream_sha256

LINES = tuple(f'{{"index": {i}, "active": true}}\n' for i in range(4096))
PAYLOAD = bytes(range(256)) * 4096
DIGEST = "fbbab289f7f94b25736c58be46a994c441fd02552cc6022352e3d86d2fab7c83"


@pytest.mark.benchmark
def test_bench_iter_jsonl(benchmark: BenchmarkFixture) -> None:
    def consume() -> list[JsonValue]:
        return list(iter_jsonl(LINES))

    records = benchmark(consume)
    assert len(records) == len(LINES)
    assert records[-1] == {"index": 4095, "active": True}


@pytest.mark.benchmark
def test_bench_file_facts_hash(benchmark: BenchmarkFixture) -> None:
    def digest() -> str:
        return _stream_sha256(BytesIO(PAYLOAD))

    assert benchmark(digest) == DIGEST
