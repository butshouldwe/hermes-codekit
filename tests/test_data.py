"""YAML subset: differential against PyYAML ``safe_load`` (test-only dependency)."""

import datetime as dt
import linecache
import math
import sys
from collections.abc import Callable
from types import FrameType
from typing import Any

import pytest
import yaml

from codekit.data import load_yaml, loads_json, parse_frontmatter
from codekit.errors import YamlSubsetError

SUPPORTED = [
    "",
    "# only a comment\n",
    "a: 1\nb: two\nc: 3.5\nd: true\ne: no\nf: ~\ng:\n",
    "name: x\nlist:\n  - a\n  - b\n",
    "list:\n- a\n- b\nafter: 1\n",
    "- a\n- - nested\n  - more\n- k: v\n  k2: v2\n",
    "outer:\n  inner:\n    deep: [1, two, '3', \"4\"]\n  empty: []\n  map: {}\n",
    "q1: 'it''s'\nq2: \"tab\\tnew\\nline \\u00e9\"\nq3: 'a # not comment'\n",
    "url: http://x.test/a#frag\ncolon: a:b\ntrail: value  # comment\n",
    "hex: 0x1F\nneg: -12\nplus: +3\ninf: .inf\nninf: -.Inf\nf: 1.5e+3\n",
    "date: 2026-11-30\nversion: 1.2.3\nsemver: v1.0\n",
    "lit: |\n  line one\n    indented\n  line three\nnext: 1\n",
    "keep: |+\n  a\n\n\nstrip: |-\n  b\n\nfold: >\n  one\n  two\n\n  three\nend: 1\n",
    "multi: this is\n  continued here\nk: v\n",
    "'quoted key': 1\n\"dq key\": 2\n3: int key\nnull: null key\n",
    'description: "Use when x. Behaviour: y"\ntags: [a, b-c, d_e]\n',
    "a:\n  - b: 1\n    c:\n      - d\n  - e\n",
    "\ufeffbom: 1\n",
    "crlf: 1\r\nlist:\r\n  - x\r\n",
]


@pytest.mark.parametrize("doc", SUPPORTED)
def test_matches_pyyaml_safe_load(doc: str) -> None:
    assert load_yaml(doc) == yaml.safe_load(doc)


def test_nan_matches_pyyaml() -> None:
    assert math.isnan(load_yaml("x: .nan")["x"]) and math.isnan(yaml.safe_load("x: .nan")["x"])


REFUSED = [
    "a: &anchor 1\nb: *anchor\n",
    "a: !!str 1\n",
    "%YAML 1.2\n---\na: 1\n",
    "---\na: 1\n---\nb: 2\n",
    "? complex\n: key\n",
    "a: {b: 1}\n",
    "a: [[1]]\n",
    "a: 1\na: 2\n",
    "a:\n\tb: 1\n",
    "a: 0123\n",
    "a: 1_000\n",
    "a: 1e5\n",
    "a: 12:30\n",
    "a: 2026-11-30T10:00:00Z\n",
    "a: 'unterminated\n",
    "a: b: c\n",
    "a: >\n  x\n    more indented\n",
    "a: 1\n  b: 2\n",
    "a: x\n  b: continuation looks like a key\n",
]


@pytest.mark.parametrize("doc", REFUSED)
def test_refuses_outside_the_subset(doc: str) -> None:
    with pytest.raises(YamlSubsetError):
        load_yaml(doc)


def test_ambiguous_scalars_parse_when_quoted() -> None:
    assert load_yaml("a: '0123'\nb: '12:30'") == {"a": "0123", "b": "12:30"}


def test_frontmatter_split() -> None:
    fm = parse_frontmatter("---\nname: x\ntags: [a]\n---\n# Body\ntext\n")
    assert fm.meta == {"name": "x", "tags": ["a"]}
    assert fm.body == "# Body\ntext\n"


def test_frontmatter_absent_and_empty() -> None:
    assert parse_frontmatter("# no fm\n").meta == {}
    assert parse_frontmatter("---\n---\nbody").meta == {}


def test_frontmatter_unterminated_or_not_mapping() -> None:
    with pytest.raises(YamlSubsetError, match="no closing"):
        parse_frontmatter("---\nname: x\n")
    with pytest.raises(YamlSubsetError, match="not a mapping"):
        parse_frontmatter("---\n- a\n---\n")


def test_loads_json_tolerates_bom_and_bytes() -> None:
    assert loads_json(b'\xef\xbb\xbf{"a": "x\ny"}') == {"a": "x\ny"}


def test_dates_are_dates() -> None:
    assert load_yaml("d: 2026-01-02") == {"d": dt.date(2026, 1, 2)}


# Review round 1 (F6 to F8): each value is PyYAML's, or a refusal, never a third answer.
PARITY_OR_REFUSE = [
    *(
        f"x: {v}\n"
        for v in [
            "-.5",
            "+.5",
            ".5",
            "-0.5",
            "+1.",
            "1.",
            "0xFF_FF",
            ".1_0",
            "1_0.5",
            "1.0_0e+2",
            "1.5E+3",
            "1.5e3",
            ".5e3",
            ".5e+3",
            "1e5",
            "0o17",
            "0b101",
            "+0x1F",
            "-0x1f",
            "190:20:30",
            "1:20.5",
            "0123",
            "00",
            "012.5",
            "-.inf",
            "+.inf",
            ".NaN",
            "=",
            "<<",
            "2026-1-2",
            "2026-01-02 10:00:00",
            "1_000",
            "+0",
            "-0",
            "0.",
            "._1",
            "1__2",
        ]
    ),
    "+.5: x\n",
    "-.5: x\n",
    "[-.5, +.5]\n",
    "- -.5\n- 0xFF_FF\n",
]
BLOCKS = (
    [
        f"x: {style}{chomp}\n{body}"
        for style in "|>"
        for chomp in ("", "-", "+")
        for body in [
            "  a\n",
            "  a",
            "  a\n\n",
            "  a\n\n\n",
            "  a\n  b\n",
            "  a\n \n",
            "\n  a\n",
            "",
        ]
    ]
    + [f"x: |{c}\n  a\ny: 1\n" for c in ("", "-", "+")]
    + ["x: |+\n  a\n\ny: 1\n"]
)


@pytest.mark.parametrize("doc", PARITY_OR_REFUSE + BLOCKS)
def test_value_is_pyyaml_or_refused(doc: str) -> None:
    try:
        want = yaml.safe_load(doc)
    except yaml.YAMLError:
        with pytest.raises(YamlSubsetError):
            load_yaml(doc)
        return
    try:
        got = load_yaml(doc)
    except YamlSubsetError:
        return
    assert _same(got, want), (got, want)


def _same(a: object, b: object) -> bool:
    if type(a) is not type(b):
        return False
    if isinstance(a, dict) and isinstance(b, dict):
        return list(a) == list(b) and all(_same(a[k], b[k]) for k in a)
    if isinstance(a, list) and isinstance(b, list):
        return len(a) == len(b) and all(_same(x, y) for x, y in zip(a, b, strict=True))
    if isinstance(a, float) and isinstance(b, float) and math.isnan(a):
        return math.isnan(b)
    return a == b


# Line breaks other than LF and CRLF. PyYAML folds or
# rejects them; the subset refuses them so it never returns a third answer.
BREAKS = [
    "1\r2",
    "x: a\rb\n",
    'x: "a\rb"\n',
    "x: |\n  a\rb\n",
    "1\x852",
    "x: a\x85\n",
    "x: a\u2028b\n",
    'x: "a\u2029b"\n',
]


@pytest.mark.parametrize("doc", BREAKS)
def test_other_line_breaks_are_refused(doc: str) -> None:
    with pytest.raises(YamlSubsetError, match="line break"):
        load_yaml(doc)


@pytest.mark.parametrize("doc", BREAKS)
def test_other_line_breaks_keep_pyyaml_parity(doc: str) -> None:
    test_value_is_pyyaml_or_refused(doc)


def test_crlf_still_parses() -> None:
    assert load_yaml("a: 1\r\nb: 2\r\n") == {"a": 1, "b": 2}


# Whitespace and comments where the subset used to differ from PyYAML without refusing:
# YAML whitespace is space and tab only, a whitespace-only line inside a literal block
# keeps its spaces past the block indent, and a comment ends a plain scalar.
PARITY = [
    "x: |\n  a\n    \n  b\n",
    "x: |\n  a\n   \n",
    "x: |+\n  a\n     \n",
    "x: |\n  a\n    \ny: 1\n",
    "x: |\n    \n  a\n",
    "x: |\n     \n",
    "x: >\n  a\n    \n  b\n",
    "x: value\u00a0\n",
    "x: \u00a0value\n",
    "x: a\u2003\n",
    "- \u00a0\n",
    "\u00a0\n",
    "x: [a\u00a0, b]\n",
    "x: a # comment\n  b\n",
    "- a # comment\n  b\n",
    "x: a\n  b # comment\n  c\n",
    "x: |+\n     \n",
    "x: |\n   \n  a\n",
    "x: |\n  \n  a\n",
    "x: |\n  a\n \t\n",
    "x: '\u00a0'\n",
    "x: a\n\u00a0\n",
]


@pytest.mark.parametrize("doc", PARITY)
def test_whitespace_and_comment_parity(doc: str) -> None:
    test_value_is_pyyaml_or_refused(doc)


def test_literal_block_keeps_spaces_past_its_indent() -> None:
    assert load_yaml("x: |\n  a\n    \n  b\n") == {"x": "a\n  \nb\n"}


def test_non_breaking_space_is_content() -> None:
    assert load_yaml("x: value\u00a0\n") == {"x": "value\u00a0"}


def test_comment_ends_a_plain_scalar() -> None:
    with pytest.raises(YamlSubsetError, match="comment"):
        load_yaml("x: a # comment\n  b\n")


# Review round 2: inputs that returned a value where PyYAML returns another or raises.
ROUND2 = [
    "? :\u00a0",
    "? a\n",
    "x: -\n \u00a0",
    "x: 2000-01-01\n  00:00:00\n",
    "[\u00a0[]]",
    "x: [a, b{c}]\n",
    "\v!",
    "x: a\x00\n",
    "x: '\x07'\n",
    "a\t",
    "\t\n",
    "---\t",
    "x: a\t\n",
    "x: 'a\tb'\n",
    "x: a\n  b\t\n",
    "x: 1\n\t\ny: 2\n",
    '"\\ud800\\udc00"',
    'x: "\\uDBFF\\uDFFF"\n',
    ".nan: a\n.nan: b\n",
    "- .nan\n- .nan\n",
    "x: |\n  a\tb\n",
    "# a\tb\nx: 1\n",
]


@pytest.mark.parametrize("doc", ROUND2)
def test_round2_parity(doc: str) -> None:
    test_value_is_pyyaml_or_refused(doc)


def test_tabs_kept_in_block_scalars_and_comments() -> None:
    assert load_yaml("x: |\n  a\tb\n") == {"x": "a\tb\n"}
    assert load_yaml("# a\tb\nx: 1\n") == {"x": 1}


def test_repeated_nan_key_is_a_duplicate() -> None:
    with pytest.raises(YamlSubsetError, match="duplicate key"):
        load_yaml(".nan: a\n.nan: b\n")


# Review round 3: PyYAML's 1024-character implicit-key limit, and over-long integers.
KEY_SPANS = [
    ("a" * 1024 + ": 1\n", True),
    ("a" * 1025 + ": 1\n", False),
    ("a" + " " * 1023 + ":\n", True),
    ("a" + " " * 1024 + ":\n", False),
    ('"' + "a" * 1022 + '": 1\n', True),
    ('"' + "a" * 1023 + '": 1\n', False),
    ("- " + "a" * 1024 + ": 1\n", True),
    ("- " + "a" * 1025 + ": 1\n", False),
    ("x:\n  " + "a" * 1025 + ": 1\n", False),
]


@pytest.mark.parametrize(("doc", "accepted"), KEY_SPANS)
def test_implicit_key_span_limit(doc: str, accepted: bool) -> None:
    test_value_is_pyyaml_or_refused(doc)
    if accepted:
        load_yaml(doc)
    else:
        with pytest.raises(YamlSubsetError, match="1024"):
            load_yaml(doc)


def test_overlong_integer_is_a_subset_error() -> None:
    with pytest.raises(YamlSubsetError, match="too long"):
        load_yaml("1" * 4301)


# Issue #4: deep nesting. The subset caps nesting at a depth PyYAML always reaches,
# and a stack that runs out anyway still surfaces as YamlSubsetError.
def _seqs(n: int) -> str:
    return "- " * n + "a"


def _maps(n: int) -> str:
    return "".join(" " * i + "k:\n" for i in range(n - 1)) + " " * (n - 1) + "k: 1\n"


def _mixed(n: int) -> str:
    """``n`` lines alternating ``k:`` (one mapping) and ``- k:`` (a sequence and a mapping)."""
    lines, col = [], 0
    for i in range(n):
        lines.append(" " * col + ("k:" if i % 2 == 0 else "- k:"))
        col += 2 if i % 2 == 0 else 4
    return "\n".join([*lines[:-1], lines[-1] + " 1"]) + "\n"


@pytest.mark.parametrize("make", [_seqs, _maps])
def test_nesting_at_the_limit_matches_pyyaml(make: Callable[[int], str]) -> None:
    doc = make(100)
    test_value_is_pyyaml_or_refused(doc)
    load_yaml(doc)


@pytest.mark.parametrize("make", [_seqs, _maps])
@pytest.mark.parametrize("depth", [101, 493, 2000])
def test_nesting_past_the_limit_is_refused(make: Callable[[int], str], depth: int) -> None:
    with pytest.raises(YamlSubsetError, match="nesting deeper than 100"):
        load_yaml(make(depth))


def test_mixed_nesting_counts_every_collection() -> None:
    test_value_is_pyyaml_or_refused(_mixed(66))  # 99 collections
    assert load_yaml(_mixed(66)) is not None
    with pytest.raises(YamlSubsetError, match="nesting deeper than 100"):
        load_yaml(_mixed(68))  # 102 collections


def test_exhausted_stack_is_a_subset_error() -> None:
    limit = sys.getrecursionlimit()

    def deep(n: int) -> Any:
        return deep(n - 1) if n else load_yaml(_seqs(90))

    sys.setrecursionlimit(200)
    try:
        with pytest.raises(YamlSubsetError, match="stack"):
            deep(50)
    finally:
        sys.setrecursionlimit(limit)


def test_depth_counts_nesting_not_siblings() -> None:
    wide = "".join(f"- k{i}:\n    - {i}\n" for i in range(300))
    test_value_is_pyyaml_or_refused(wide)
    assert len(load_yaml(wide)) == 300
    wide_map = "".join(f"k{i}:\n  j: [{i}]\n" for i in range(300))
    assert len(load_yaml(wide_map)) == 300


# Review of #5: flow collections count toward the cap, and a caller whose stack is
# already deep gets a refusal wherever PyYAML could run out of stack.
def _flow_tail(n: int, flow: str = "[a]") -> str:
    return "- " * (n - 1) + flow


@pytest.mark.parametrize("flow", ["[a]", "[]", "{}"])
def test_flow_collections_count_toward_the_cap(flow: str) -> None:
    test_value_is_pyyaml_or_refused(_flow_tail(100, flow))
    load_yaml(_flow_tail(100, flow))
    with pytest.raises(YamlSubsetError, match="nesting deeper than 100"):
        load_yaml(_flow_tail(101, flow))
    with pytest.raises(YamlSubsetError, match="nesting deeper than 100"):
        parse_frontmatter("---\nk:\n  " + "- " * 99 + flow + "\n---\n")


def _frames() -> int:
    frame: FrameType | None = sys._getframe()
    n = 0
    while frame is not None:
        n, frame = n + 1, frame.f_back
    return n


def _at_depth(target: int, fn: Callable[[], Any]) -> Any:
    """Call ``fn`` with the stack ``target`` frames deep (as counted from here)."""

    def down(k: int) -> Any:
        return down(k - 1) if k else fn()

    return down(max(target - _frames(), 0))


def test_deep_caller_stack_is_refused_where_pyyaml_fails() -> None:
    doc = _seqs(100)
    at = sys.getrecursionlimit() - 205  # PyYAML needs about 215 frames for 100 levels
    with pytest.raises(RecursionError):
        _at_depth(at, lambda: yaml.safe_load(doc))
    with pytest.raises(YamlSubsetError, match="stack"):
        _at_depth(at, lambda: load_yaml(doc))


@pytest.mark.parametrize("make", [_seqs, _maps, _flow_tail])
def test_parity_at_every_caller_depth(make: Callable[[int], str]) -> None:
    doc = make(100)
    accepted = 0
    for at in range(0, sys.getrecursionlimit() - 20, 9):
        try:
            got = _at_depth(at, lambda: load_yaml(doc))
        except YamlSubsetError:
            continue
        accepted += 1
        assert _at_depth(at, lambda: yaml.safe_load(doc)) == got, at
    assert accepted > 20, accepted


# Review round 2 of #5: the stack check measures the real remaining budget (a caller
# recursing through __call__ uses more than its frame chain shows), and building the
# parser is inside the RecursionError handler.
class _CallableCaller:
    def __call__(self, k: int, fn: Callable[[], Any]) -> Any:
        return self(k - 1, fn) if k else fn()


def _plain_caller(k: int, fn: Callable[[], Any]) -> Any:
    return _plain_caller(k - 1, fn) if k else fn()


_CALLERS = [_plain_caller, _CallableCaller()]


def _outcome(caller: Callable[[int, Callable[[], Any]], Any], k: int, fn: Callable[[], Any]) -> Any:
    try:
        return ("ok", caller(k, fn))
    except YamlSubsetError:
        return ("refused", None)
    except RecursionError as exc:
        return ("recursion", exc)


@pytest.mark.parametrize("caller", _CALLERS, ids=["function", "callable"])
@pytest.mark.parametrize("make", [_seqs, _maps, _flow_tail, _mixed])
def test_parity_at_every_caller_depth_for_every_caller(
    caller: Callable[[int, Callable[[], Any]], Any], make: Callable[[int], str]
) -> None:
    doc = make(66 if make is _mixed else 100)
    accepted = 0
    for k in range(0, sys.getrecursionlimit(), 3):
        kind, got = _outcome(caller, k, lambda: load_yaml(doc))
        if kind != "ok":
            continue
        accepted += 1
        assert _outcome(caller, k, lambda: yaml.safe_load(doc)) == ("ok", got), k
    assert accepted > 50, accepted


def test_callable_caller_never_parses_where_pyyaml_fails() -> None:
    doc, caller = _seqs(100), _CallableCaller()
    pyyaml_fails = [
        k
        for k in range(sys.getrecursionlimit())
        if _outcome(caller, k, lambda: yaml.safe_load(doc))[0] == "recursion"
    ]
    assert pyyaml_fails
    for k in range(pyyaml_fails[0], sys.getrecursionlimit()):
        assert _outcome(caller, k, lambda: load_yaml(doc))[0] != "ok", k


def _escape_point(exc: BaseException) -> tuple[str, str]:
    """The function and source line where a RecursionError stopped inside codekit."""
    tb, last = exc.__traceback__, ("outside codekit", "")
    while tb is not None:
        code = tb.tb_frame.f_code
        if code.co_filename.endswith("codekit/data.py"):
            last = (code.co_name, linecache.getline(code.co_filename, tb.tb_lineno).strip())
        tb = tb.tb_next
    return last


def _allowed_escape(point: tuple[str, str]) -> bool:
    """Where a RecursionError may leave codekit: before parsing starts.

    That is: outside codekit, in parse_frontmatter's splitting (it parses nothing
    itself), or at load_yaml's first statement, which builds the stack error.
    """
    func, line = point
    return func in ("outside codekit", "parse_frontmatter") or (
        func == "load_yaml" and line.startswith("stack_error = ")
    )


def _floor(caller: Callable[[int, Callable[[], Any]], Any]) -> int:
    """The smallest caller depth at which even a trivial call runs out of stack."""
    return next(
        k
        for k in range(sys.getrecursionlimit())
        if _outcome(caller, k, lambda: None)[0] == "recursion"
    )


# The README promise: only a stack within a few calls of Python's limit raises
# RecursionError, and yaml.safe_load raises it there too. Catching it needs a call of
# its own, so no handler can move that boundary to zero.
_NEAR_LIMIT = 3


@pytest.mark.parametrize("caller", _CALLERS, ids=["function", "callable"])
@pytest.mark.parametrize(
    ("call", "pyyaml"),
    [
        (lambda: load_yaml("\x00"), lambda: yaml.safe_load("\x00")),
        (lambda: parse_frontmatter("---\n\x00\n---\n"), lambda: yaml.safe_load("\x00")),
        (lambda: load_yaml(_seqs(5)), lambda: yaml.safe_load(_seqs(5))),
        (lambda: load_yaml("a"), lambda: yaml.safe_load("a")),
    ],
    ids=["invalid-char", "frontmatter", "shallow", "plain"],
)
def test_recursion_error_only_within_a_few_calls_of_the_limit(
    caller: Callable[[int, Callable[[], Any]], Any],
    call: Callable[[], Any],
    pyyaml: Callable[[], Any],
) -> None:
    floor = _floor(caller)
    escapes = 0
    for k in range(floor - 60, floor + 1):
        kind, got = _outcome(caller, k, call)
        if kind == "recursion":
            escapes += 1
            assert k >= floor - _NEAR_LIMIT, (k, floor)
            assert _allowed_escape(_escape_point(got)), (k, _escape_point(got))
            assert _outcome(caller, k, pyyaml)[0] == "recursion", k
    assert 0 < escapes <= _NEAR_LIMIT + 1, escapes
