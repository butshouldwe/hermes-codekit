"""Seeded differential fuzz: ``load_yaml`` must equal ``yaml.safe_load`` or refuse.

Documents are built from short fragments chosen to hit the edges the subset
handles: indicators, comments, tabs, Unicode spaces, block scalar headers,
number-like and time-like text, and uneven indentation. The seed is fixed, so a
failure reproduces exactly; the printed document is the reproducer.
"""

import math
import random
from typing import Any

import pytest
import yaml

from codekit.data import load_yaml
from codekit.errors import YamlSubsetError

ATOMS = [
    "a", "b", "x", "1", "0", "-1", "1.5", ".nan", ".inf", "yes", "no", "null", "~", "true",
    "2000-01-01", "12:30", "0x1F", "-0x1", "1e3", "'q'", '"d"', '"\\u00e9"', "[a, b]", "[]",
    "{}", "|", "|-", "|+", ">", ">-", "#", "# c", "-", "- ", "?", "? ", ":", ": ", " ", "  ",
    "\t", "\u00a0", "\u2003", "&a", "*a", "!t", "%", "@", "`", "'", '"', "a b", "a:b", "a #b",
    "a# b", "---", "...",
]  # fmt: skip
DOCS_PER_SEED = 20_000


def _doc(rng: random.Random) -> str:
    lines = []
    for _ in range(rng.randint(1, 5)):
        indent = " " * rng.choice([0, 0, 0, 1, 2, 2, 3, 4, 4, 6])
        lines.append(
            indent + "".join(rng.choice(ATOMS) for _ in range(rng.choice([1, 1, 2, 2, 3])))
        )
    return "\n".join(lines) + rng.choice(["", "\n"])


def _norm(value: Any) -> Any:
    """A comparable form: types kept, NaN made equal to itself, key order kept."""
    if isinstance(value, float) and math.isnan(value):
        return ("nan",)
    if isinstance(value, dict):
        return ("dict", tuple((_norm(k), _norm(v)) for k, v in value.items()))
    if isinstance(value, list):
        return ("list", tuple(_norm(v) for v in value))
    return (type(value).__name__, value)


@pytest.mark.parametrize("seed", [1, 2, 3])
def test_fuzz_matches_pyyaml_or_refuses(seed: int) -> None:
    rng = random.Random(seed)
    accepted = 0
    for _ in range(DOCS_PER_SEED):
        doc = _doc(rng)
        try:
            got = load_yaml(doc)
        except YamlSubsetError:
            continue
        accepted += 1
        try:
            want = yaml.safe_load(doc)
        except yaml.YAMLError as exc:
            pytest.fail(f"accepted {doc!r} as {got!r}; PyYAML raises {type(exc).__name__}")
        assert _norm(got) == _norm(want), f"{doc!r}: subset {got!r}, PyYAML {want!r}"
    # The generator must keep exercising the accepting paths, or the test proves nothing.
    assert accepted > DOCS_PER_SEED // 20, accepted
