"""JSON, YAML-subset and frontmatter parsing with no third-party dependency.

The ``execute_code`` kernel has no PyYAML: ``import yaml`` failed 36 times in the mined
corpus. ``load_yaml`` parses the block YAML that config and frontmatter use, returns what
``yaml.safe_load`` returns for it, and raises ``YamlSubsetError`` for everything else.
It never guesses. Where YAML 1.1 (PyYAML) and YAML 1.2 read a scalar differently (``0123``,
``1_000``, ``1e5``, times of day) it refuses and asks for quotes.

Supported: block mappings and sequences (including ``- key: value`` items and sequences at
the parent key's indent), plain/single/double-quoted scalars, multi-line plain scalars,
``|``/``>`` block scalars with ``-``/``+`` chomping, flat flow sequences of scalars, empty
``{}``, comments. Refused: anchors, aliases, tags, directives, multiple documents, complex
keys, non-empty flow mappings, nested flow collections, tabs in indentation, duplicate keys.
"""

from __future__ import annotations

import datetime as _dt
import json
import re
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from typing import Any, TypeAlias, cast

from codekit.errors import JsonError, YamlSubsetError

JsonValue: TypeAlias = str | int | float | bool | list["JsonValue"] | dict[str, "JsonValue"] | None

_DECODER = json.JSONDecoder(strict=False)
_JSON_WS = re.compile(r"[ \t\n\r]*")  # JSON's whitespace; json.loads rejects any other
_NUMBER_START = frozenset("-0123456789")
_NUMBER_TAIL = frozenset("0123456789.eE+-")
# Match only the complete Hermes tools.results.truncation_notice as emitted by its
# tool callers: literal LF pairs, known labels and units, comma-grouped ASCII counts.
# Scan the decoded text without changing it; everything else follows the JSON decoder.
_HERMES_COUNT = r"(?:0|[1-9][0-9]{0,2}(?:,[0-9]{3})*)"
_HERMES_CUT = re.compile(
    rf"\n\n\.\.\. \[(?:OUTPUT|MCP RESULT) TRUNCATED - "
    rf"({_HERMES_COUNT}) (chars|bytes) omitted out of ({_HERMES_COUNT}) total\] \.\.\.\n\n"
)


def _reject_hermes_cut(text: str, *, stream: bool = False) -> None:
    if match := _HERMES_CUT.search(text):
        omitted, unit, total = match.groups()
        reason = (
            f"Hermes truncated output ({omitted} {unit} omitted out of {total} total); "
            "rerun the command in smaller batches before parsing"
        )
        document = _complete_before(text, match.start()) if stream else None
        if document is not None:
            reason = f"document {document}: {reason}"
        raise JsonError(reason, text, match.start() + 2, document)


def _skip_ws(text: str, pos: int = 0) -> int:
    match = _JSON_WS.match(text, pos)
    return match.end() if match else pos


def _excerpt(text: str, pos: int) -> str:
    return repr(text[max(0, pos - 20) : pos + 20])


def _line(text: str, pos: int) -> int:
    return text.count("\n", 0, pos) + 1


def _decode_input(text: str | bytes) -> tuple[str, int]:
    """Return the caller's text and where JSON starts (after a UTF-8 BOM), or raise."""
    if isinstance(text, bytes):
        raw = text
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError as err:
            shown = raw.decode("utf-8", "replace")
            pos = len(raw[: err.start].decode("utf-8"))
            raise JsonError(f"input is not UTF-8 at byte {err.start}", shown, pos) from None
    return text, (1 if text.startswith("\ufeff") else 0)


def _decode_one(text: str, pos: int, start: int, document: int | None) -> tuple[Any, int]:
    """Decode the document at ``pos``; every failure becomes a ``JsonError``."""
    where = f"document {document}: " if document is not None else ""
    try:
        value, end = _DECODER.raw_decode(text, pos)
    except json.JSONDecodeError as err:
        if _skip_ws(text, start) == len(text):
            reason = "input is empty or only whitespace; did the command fail or print nothing?"
        elif err.msg == "Expecting value" and err.pos == _skip_ws(text, start):
            reason = (
                f"input does not start with JSON: {_excerpt(text, err.pos)}; if stderr is "
                "mixed into run() output, use run(..., exact=True) and parse .output"
            )
        else:
            reason = f"{err.msg} near {_excerpt(text, err.pos)}"
        raise JsonError(f"{where}{reason}", text, err.pos, document) from None
    except RecursionError:
        reason = "nesting is too deep for the Python stack"
        raise JsonError(f"{where}{reason}", text, pos, document) from None
    except ValueError as err:  # e.g. an integer longer than sys.get_int_max_str_digits()
        raise JsonError(f"{where}{err}", text, pos, document) from None
    if end < len(text) and text[pos] in _NUMBER_START and text[end] in _NUMBER_TAIL:
        reason = f"malformed number near {_excerpt(text, pos)}"  # "1e+", "1.", "01"
        raise JsonError(f"{where}{reason}", text, end, document)
    return value, end


def loads_json(text: str | bytes) -> Any:
    """Parse exactly one JSON document, accepting a UTF-8 BOM and raw control characters.

    Every failure raises ``JsonError`` (a ``json.JSONDecodeError``) naming the cause: empty
    input, text before the JSON, trailing text, or a second document, which
    ``loads_json_stream`` reads. Positions index the text as passed, BOM included.

    Refuses Hermes's complete truncation notice with its raw line breaks, even inside a
    string (which strict JSON does not allow). A missing or changed notice is not detected.
    """
    text, start = _decode_input(text)
    _reject_hermes_cut(text)
    value, end = _decode_one(text, _skip_ws(text, start), start, None)
    rest = _skip_ws(text, end)
    if rest == len(text):
        return value
    line = _line(text, rest)
    try:
        _decode_one(text, rest, start, None)
    except JsonError:
        reason = f"trailing text after the JSON document at line {line} near {_excerpt(text, rest)}"
    else:
        reason = (
            f"a second JSON document starts at line {line} near {_excerpt(text, rest)}; "
            "for JSON Lines or several documents use loads_json_stream"
        )
    raise JsonError(reason, text, rest)


def iter_jsonl(lines: Iterable[str]) -> Iterator[JsonValue]:
    """Yield one JSON value per input line without reading ahead.

    Uses the decoding rules of ``loads_json``. Blank lines and multiline
    records raise ``JsonError``. Its message names the 1-based input line;
    ``doc`` and ``pos`` still refer to that line's text.
    """
    for number, line in enumerate(lines, 1):
        newline = line.find("\n", 0, len(line) - 1)
        if newline != -1:
            raise JsonError(f"JSONL line {number}: expected one physical line", line, newline)
        try:
            value = loads_json(line)
        except JsonError as err:
            raise JsonError(f"JSONL line {number}: {err.reason}", err.doc, err.pos) from None
        yield cast(JsonValue, value)


def _complete_before(text: str, stop: int) -> int:
    """How many documents end, whitespace-separated, before ``stop``.

    Uses the same checks as ``loads_json_stream``, so a malformed-number prefix such as
    the ``1`` of ``1e+`` is not counted as a document.
    """
    prefix = text[:stop]
    start = 1 if prefix.startswith("\ufeff") else 0
    count, pos = 0, _skip_ws(prefix, start)
    while pos < stop:
        try:
            _, end = _decode_one(prefix, pos, start, count)
        except JsonError:
            break
        if end >= stop and prefix[pos] in _NUMBER_START:
            break  # the bad byte may continue this number
        count += 1
        if end >= stop or _skip_ws(prefix, end) == end:
            break  # the next document starts at the bad byte, or with no whitespace
        pos = _skip_ws(prefix, end)
    return count


def loads_json_stream(text: str | bytes) -> list[Any]:
    """Parse whitespace-separated JSON documents: JSON Lines, ``jq`` output, pretty streams.

    Empty input returns ``[]``. Documents must be separated by whitespace; ``{}{}`` raises.
    A bad document raises ``JsonError`` with ``document`` set to its 0-based index.

    Like ``loads_json``, refuses Hermes's complete truncation notice with raw line breaks,
    even inside a string. A missing or changed notice is not detected.
    """
    try:
        text, start = _decode_input(text)
    except JsonError as err:
        index = _complete_before(err.doc, err.pos)
        raise JsonError(f"document {index}: {err.reason}", err.doc, err.pos, index) from None
    _reject_hermes_cut(text, stream=True)
    values: list[Any] = []
    pos = _skip_ws(text, start)
    while pos < len(text):
        value, end = _decode_one(text, pos, start, len(values))
        values.append(value)
        pos = _skip_ws(text, end)
        if pos == end and pos < len(text):
            reason = f"document {len(values)}: no whitespace before it near {_excerpt(text, pos)}"
            raise JsonError(reason, text, pos, len(values))
    return values


# --- scalar resolution (PyYAML safe_load parity, ambiguous forms refused) -------------

_NULL = {"", "~", "null", "Null", "NULL"}
_TRUE = {"true", "True", "TRUE", "yes", "Yes", "YES", "on", "On", "ON"}
_FALSE = {"false", "False", "FALSE", "no", "No", "NO", "off", "Off", "OFF"}
_INT = re.compile(r"[-+]?(?:0|[1-9][0-9]*)")
_HEX = re.compile(r"[-+]?0x[0-9a-fA-F]+")
# PyYAML's float spelling minus underscores and sexagesimal: only a dot-leading form with
# no sign (PyYAML reads ``-.5`` as a string, YAML 1.2 as a float; that one is refused).
_FLOAT = re.compile(r"[-+]?[0-9]+\.[0-9]*(?:[eE][-+][0-9]+)?|\.[0-9]+(?:[eE][-+][0-9]+)?")
_INF = re.compile(r"[-+]?\.(?:inf|Inf|INF)")
_NAN = re.compile(r"\.(?:nan|NaN|NAN)")
_DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
# PyYAML 6 implicit resolvers (yaml/resolver.py), verbatim. Text they match that the
# accepted forms above do not cover would become a number, timestamp or merge key there,
# so the subset refuses it instead of returning a string (F7).
_PYYAML_NUMBER = re.compile(
    r"[-+]?(?:[0-9][0-9_]*)\.[0-9_]*(?:[eE][-+][0-9]+)?|\.[0-9][0-9_]*(?:[eE][-+][0-9]+)?"
    r"|[-+]?[0-9][0-9_]*(?::[0-5]?[0-9])+\.[0-9_]*|[-+]?\.(?:inf|Inf|INF)|\.(?:nan|NaN|NAN)"
    r"|[-+]?0b[0-1_]+|[-+]?0[0-7_]+|[-+]?(?:0|[1-9][0-9_]*)|[-+]?0x[0-9a-fA-F_]+"
    r"|[-+]?[1-9][0-9_]*(?::[0-5]?[0-9])+"
    r"|[0-9][0-9][0-9][0-9]-[0-9][0-9]?-[0-9][0-9]?(?:[Tt]|[ \t]+)[0-9][0-9]?"
    r":[0-9][0-9]:[0-9][0-9](?:\.[0-9]*)?(?:[ \t]*(?:Z|[-+][0-9][0-9]?(?::[0-9][0-9])?))?"
    r"|<<|="
)
# YAML 1.2 core-schema numbers. Text PyYAML keeps as a string but 1.2 reads as a number
# (``-.5``, ``1e5``, ``0o17``) is refused rather than given either reading (F6).
_YAML12_NUMBER = re.compile(
    r"[-+]?[0-9]+|0o[0-7]+|0x[0-9a-fA-F]+|[-+]?(?:\.[0-9]+|[0-9]+(?:\.[0-9]*)?)(?:[eE][-+]?[0-9]+)?"
    r"|[-+]?\.(?:inf|Inf|INF)|\.(?:nan|NaN|NAN)"
)
# Number-like or time-like text that YAML 1.1 and 1.2 resolve differently.
_AMBIGUOUS = re.compile(
    r"[-+]?(?:0[0-9]+|0b[01_]+|0o[0-7_]+|[0-9][0-9_]*_[0-9_]*|[0-9]+(?:\.[0-9]*)?[eE][0-9]+"
    r"|[0-9]+\.[0-9_]*_[0-9_]*|[0-9]+(?::[0-5]?[0-9])+(?:\.[0-9_]*)?)"
    r"|[0-9]{4}-[0-9]{1,2}-[0-9]{1,2}(?:[Tt ].*)"
)


_NAN_VALUE = float("nan")


def _resolve_plain(text: str, line: int) -> Any:
    if text in _NULL:
        return None
    if text in _TRUE:
        return True
    if text in _FALSE:
        return False
    if _INT.fullmatch(text):
        try:
            return int(text)
        except ValueError as exc:  # past sys.get_int_max_str_digits()
            raise YamlSubsetError(line, f"integer too long: {exc}") from exc
    if _HEX.fullmatch(text):
        return int(text, 16)
    if _FLOAT.fullmatch(text):
        return float(text)
    if _INF.fullmatch(text):
        return float("-inf") if text.startswith("-") else float("inf")
    if _NAN.fullmatch(text):
        # One shared NaN, so a repeated ``.nan`` key hits the duplicate-key refusal;
        # PyYAML collapses such keys, a fresh NaN per key would keep both.
        return _NAN_VALUE
    if _DATE.fullmatch(text):
        try:
            return _dt.date.fromisoformat(text)
        except ValueError as exc:
            raise YamlSubsetError(line, f"invalid date {text!r}") from exc
    if (
        _AMBIGUOUS.fullmatch(text)
        or _PYYAML_NUMBER.fullmatch(text)
        or _YAML12_NUMBER.fullmatch(text)
    ):
        raise YamlSubsetError(
            line, f"scalar {text!r} reads differently in YAML 1.1 and 1.2; quote it"
        )
    return text


# YAML whitespace is space and tab only; str.strip() would also eat NBSP and the
# other Unicode spaces, which YAML reads as content.
_WS = " \t"
_OTHER_BREAK = re.compile("[\r\x85\u2028\u2029]")
# PyYAML's reader refuses any character outside this printable set, anywhere in the text.
_NON_PRINTABLE = re.compile(
    "[^\x09\x0a\x0d\x20-\x7e\x85\xa0-\ud7ff\ue000-\ufffd\U00010000-\U0010ffff]"
)
_SURROGATE = re.compile("[dD][89a-fA-F][0-9a-fA-F]{2}")
_PLAIN_START_REFUSED = set("&*!|>%@`{}],?")
_KEY_START_REFUSED = set("?&*!|>%@`[]{},#-")


def _plain(text: str, line: int) -> Any:
    if text[:1] in _PLAIN_START_REFUSED:
        raise YamlSubsetError(line, f"unsupported YAML syntax at {text[:20]!r}")
    if text.startswith("- ") or text == "-":
        raise YamlSubsetError(line, "a block sequence cannot start inline")
    if ": " in text or text.endswith(":"):
        raise YamlSubsetError(line, "mapping value not allowed inside a plain scalar; quote it")
    if "\t#" in text:
        raise YamlSubsetError(line, "tab before a comment")
    return _resolve_plain(text, line)


def _strip_comment(text: str) -> str:
    """Remove a trailing `` # comment`` from plain text."""
    cut = text.find(" #")
    return (text if cut < 0 else text[:cut]).rstrip(_WS)


def _quoted(text: str, line: int) -> tuple[str, str]:
    """Parse a quoted scalar at the start of ``text``; return ``(value, rest)``."""
    quote = text[0]
    if quote == "'":
        out, i = [], 1
        while i < len(text):
            if text[i] == "'":
                if text[i + 1 : i + 2] == "'":
                    out.append("'")
                    i += 2
                    continue
                return "".join(out), text[i + 1 :]
            out.append(text[i])
            i += 1
        raise YamlSubsetError(
            line, "unterminated single-quoted scalar (multi-line quotes unsupported)"
        )
    i = 1
    while i < len(text):
        if text[i] == "\\":
            # json.loads would pair surrogate escapes into one character; PyYAML keeps two.
            if text[i + 1 : i + 2] == "u" and _SURROGATE.fullmatch(text[i + 2 : i + 6]):
                raise YamlSubsetError(line, "surrogate \\u escapes are unsupported")
            i += 2
            continue
        if text[i] == '"':
            try:
                value = json.loads(text[: i + 1], strict=False)
            except json.JSONDecodeError as exc:
                raise YamlSubsetError(
                    line, f"unsupported escape in double-quoted scalar: {exc.msg}"
                ) from exc
            return str(value), text[i + 1 :]
        i += 1
    raise YamlSubsetError(line, "unterminated double-quoted scalar (multi-line quotes unsupported)")


def _after_quoted(rest: str, line: int) -> None:
    rest = rest.strip(_WS)
    if rest and not rest.startswith("#"):
        raise YamlSubsetError(line, f"unexpected text after quoted scalar: {rest[:20]!r}")


def _flow_seq(text: str, line: int) -> list[Any]:
    body = text.strip(_WS)
    if not body.endswith("]"):
        raise YamlSubsetError(line, "flow sequence must close on its own line")
    inner = body[1:-1].strip(_WS)
    items: list[Any] = []
    while inner:
        if inner[0] in "[{":
            raise YamlSubsetError(line, "nested flow collections are unsupported")
        if inner[0] in "'\"":
            value, rest = _quoted(inner, line)
            rest = rest.lstrip(_WS)
            if rest and not rest.startswith(","):
                raise YamlSubsetError(line, "expected ',' in flow sequence")
            items.append(value)
            inner = rest[1:].lstrip(_WS)
            continue
        token, _, inner = inner.partition(",")
        token, inner = token.strip(_WS), inner.lstrip(_WS)
        if not token:
            raise YamlSubsetError(line, "empty item in flow sequence")
        if any(ch in token for ch in ":#[]{}?"):
            raise YamlSubsetError(
                line, "flow mappings, nested collections and comments inside [] are unsupported"
            )
        items.append(_plain(token, line))
    return items


# --- block parser ----------------------------------------------------------------------


# PyYAML recurses once or more per nested collection and fails with RecursionError at a
# depth that depends on the caller's stack (about 490 nested lists at the default limit).
# The subset stops well short of that, so it never returns a value where PyYAML fails.
_MAX_DEPTH = 100


class _Parser:
    def __init__(self, text: str) -> None:
        if text.startswith("\ufeff"):
            text = text[1:]
        text = text.replace("\r\n", "\n")
        # PyYAML also breaks lines at CR, NEL, LS and PS, and folds or rejects them; the
        # subset reads only LF, so it refuses the rest rather than return a third answer.
        bad = _NON_PRINTABLE.search(text)
        if bad:
            raise YamlSubsetError(
                text.count("\n", 0, bad.start()) + 1,
                f"non-printable character {bad.group()!r}",
            )
        other = _OTHER_BREAK.search(text)
        if other:
            raise YamlSubsetError(
                text.count("\n", 0, other.start()) + 1,
                f"line break {other.group()!r} other than LF or CRLF",
            )
        # A final line break ends the last line; it does not start an empty one. Block
        # scalars need the difference: ``|+`` keeps exactly the breaks the input has (F8).
        self.final_newline = text.endswith("\n")
        self.lines = (text[:-1] if self.final_newline else text).split("\n")
        self.i = 0
        self.depth = 0
        self.max_depth = 0

    def _enter(self) -> None:
        self.depth += 1
        self.max_depth = max(self.max_depth, self.depth)
        if self.depth > _MAX_DEPTH:
            raise YamlSubsetError(self.i + 1, f"nesting deeper than {_MAX_DEPTH} collections")

    def _indent(self, raw: str) -> int:
        stripped = raw.lstrip(" ")
        if stripped.startswith("\t"):
            raise YamlSubsetError(self.i + 1, "tab in indentation")
        return len(raw) - len(stripped)

    def _no_tab(self, raw: str) -> None:
        # PyYAML reads a tab as content only inside scalars and comments, and rejects it
        # elsewhere; the subset strips tabs at line edges, so outside a comment-only line
        # and a block scalar body it refuses every tab rather than guess which reading.
        if "\t" in raw and not raw.lstrip(" ").startswith("#"):
            raise YamlSubsetError(self.i + 1, "tab outside a comment or block scalar")

    def skip(self) -> None:
        while self.i < len(self.lines):
            raw = self.lines[self.i]
            self._no_tab(raw)
            body = raw.strip(_WS)
            if body and not body.startswith("#"):
                self._indent(raw)
                if raw.startswith(("---", "...")) and raw[3:4] in ("", " "):
                    raise YamlSubsetError(self.i + 1, "document markers are unsupported here")
                if raw.startswith("%"):
                    raise YamlSubsetError(self.i + 1, "directives are unsupported")
                return
            self.i += 1

    def eof(self) -> bool:
        self.skip()
        return self.i >= len(self.lines)

    def current(self) -> tuple[int, str]:
        raw = self.lines[self.i]
        return self._indent(raw), raw.strip(_WS)

    def document(self) -> Any:
        if self.eof():
            return None
        indent, _ = self.current()
        value = self.block(indent)
        if not self.eof():
            raise YamlSubsetError(self.i + 1, "unexpected content after the document")
        return value

    def block(self, indent: int) -> Any:
        _, content = self.current()
        if content == "-" or content.startswith("- "):
            return self.sequence(indent)
        if _split_key(content, self.i + 1) is not None:
            return self.mapping(indent)
        line = self.i + 1
        self.i += 1
        return self.inline(content, indent, line)

    def mapping(self, indent: int) -> dict[Any, Any]:
        self._enter()
        result: dict[Any, Any] = {}
        while not self.eof():
            ind, content = self.current()
            if ind < indent:
                break
            line = self.i + 1
            if ind > indent:
                raise YamlSubsetError(line, "unexpected indentation")
            split = _split_key(content, line)
            if split is None:
                raise YamlSubsetError(line, f"expected 'key: value', got {content[:30]!r}")
            key, rest = split
            if key in result:
                raise YamlSubsetError(line, f"duplicate key {key!r}")
            self.i += 1
            result[key] = self.value(rest, indent, line, seq_same_indent=True)
        self.depth -= 1
        return result

    def sequence(self, indent: int) -> list[Any]:
        self._enter()
        result: list[Any] = []
        while not self.eof():
            ind, content = self.current()
            if ind < indent or not (content == "-" or content.startswith("- ")):
                if ind > indent:
                    raise YamlSubsetError(self.i + 1, "unexpected indentation")
                break
            if ind > indent:
                raise YamlSubsetError(self.i + 1, "unexpected indentation")
            line = self.i + 1
            rest = content[1:].lstrip(" ")
            column = ind + len(content) - len(rest)
            if (
                rest
                and not rest.startswith("#")
                and (rest == "-" or rest.startswith("- ") or _split_key(rest, line) is not None)
            ):
                # Compact nested node: re-read this line with the item's own indent.
                self.lines[self.i] = " " * column + rest
                result.append(self.block(column))
                continue
            self.i += 1
            result.append(self.value(rest, indent, line, seq_same_indent=False))
        self.depth -= 1
        return result

    def value(self, rest: str, parent: int, line: int, *, seq_same_indent: bool) -> Any:
        rest = rest.strip(_WS)
        if not rest or rest.startswith("#"):
            if self.eof():
                return None
            ind, content = self.current()
            if ind > parent:
                return self.block(ind)
            if seq_same_indent and ind == parent and (content == "-" or content.startswith("- ")):
                return self.sequence(ind)
            return None
        if rest[0] in "|>":
            return self.block_scalar(rest, parent, line)
        return self.inline(rest, parent, line)

    def inline(self, rest: str, parent: int, line: int) -> Any:
        if rest[0] in "'\"":
            value, after = _quoted(rest, line)
            _after_quoted(after, line)
            return value
        if rest[0] == "[":
            self._enter()  # a flow sequence is one more level; nested flow is refused
            items = _flow_seq(_strip_comment(rest), line)
            self.depth -= 1
            return items
        if rest[0] == "{":
            if _strip_comment(rest).replace(" ", "") == "{}":
                self._enter()
                self.depth -= 1
                return {}
            raise YamlSubsetError(line, "non-empty flow mappings are unsupported")
        text = _strip_comment(rest)
        commented = text != rest.strip(_WS)
        parts = [text]
        # Multi-line plain scalar: deeper-indented continuation lines fold with spaces.
        while self.i < len(self.lines):
            raw = self.lines[self.i]
            body = raw.strip(_WS)
            if not body or self._indent(raw) <= parent or body.startswith("#"):
                break
            self._no_tab(raw)
            if commented:
                raise YamlSubsetError(
                    self.i + 1, "a comment ends a plain scalar; nothing continues it"
                )
            if ": " in body or body.endswith(":") or " #" in body:
                raise YamlSubsetError(self.i + 1, "ambiguous continuation line; quote the scalar")
            parts.append(body)
            self.i += 1
        if len(parts) > 1:
            if any(p[:1] in _PLAIN_START_REFUSED for p in parts):
                raise YamlSubsetError(line, "unsupported syntax in a multi-line scalar")
            return _plain(" ".join(parts), line)
        return _plain(text, line)

    def block_scalar(self, header: str, parent: int, line: int) -> str:
        header = _strip_comment(header)
        style, chomp = header[0], header[1:]
        if chomp not in ("", "-", "+"):
            raise YamlSubsetError(line, f"unsupported block scalar header {header!r}")
        body: list[str] = []
        indent: int | None = None
        leading = 0  # widest space-only line before the first content line
        while self.i < len(self.lines):
            raw = self.lines[self.i]
            if not raw.strip(" "):
                # A space-only line is empty up to the block indent; spaces past it are
                # content, as PyYAML keeps them. A tab-only line falls through to the
                # tab-in-indentation refusal.
                if indent is None:
                    leading = max(leading, len(raw))
                body.append("" if indent is None else raw[indent:])
                self.i += 1
                continue
            ind = self._indent(raw)
            if indent is None:
                if ind <= parent:
                    break
                if leading > ind:
                    # PyYAML takes the block indent from such a line; the subset does not.
                    raise YamlSubsetError(
                        line, "a blank line before the block's first line is indented deeper"
                    )
                indent = ind
            if ind < indent:
                break
            body.append(raw[indent:])
            self.i += 1
        trailing = 0
        while body and body[-1] == "":
            body.pop()
            trailing += 1
        # Line breaks after the last content line: its own, one per trailing blank line,
        # less one when the scalar runs to the end of input with no final line break.
        at_eof = self.i >= len(self.lines) and not self.final_newline
        if not body:
            return "\n" * max(trailing - at_eof, 0) if chomp == "+" else ""
        text = "\n".join(body) if style == "|" else _fold(body, line)
        breaks = 1 + trailing - at_eof
        if chomp == "-":
            return text
        if chomp == "+":
            return text + "\n" * breaks
        return text + ("\n" if breaks else "")


def _fold(lines: list[str], line: int) -> str:
    """Fold ``>`` scalar lines: a line break becomes a space, a blank line a newline."""
    out: list[str] = []
    blanks, started = 0, False
    for ln in lines:
        if ln.startswith((" ", "\t")):
            raise YamlSubsetError(line, "more-indented lines in a folded scalar are unsupported")
        if ln == "":
            blanks += 1
            continue
        # Leading blank lines each keep a newline; between content lines a single break
        # folds to a space and each blank line in between is a newline.
        out.append(" " if started and not blanks else "\n" * blanks)
        out.append(ln)
        blanks, started = 0, True
    return "".join(out)


def _key_span(colon: int, line: int) -> None:
    """Refuse an implicit key whose ':' sits more than 1024 characters past its start.

    PyYAML stops treating text as a possible key after 1024 characters, so it rejects
    such a line; ``colon`` counts source characters, quotes and spaces included.
    """
    if colon > 1024:
        raise YamlSubsetError(line, "implicit key longer than 1024 characters")


def _split_key(content: str, line: int) -> tuple[Any, str] | None:
    """``(key, rest)`` when ``content`` starts with a mapping key, else ``None``."""
    if content[:1] in "'\"":
        try:
            key, after = _quoted(content, line)
        except YamlSubsetError:
            return None
        if after.startswith(":") and after[1:2] in ("", " "):
            _key_span(len(content) - len(after), line)
            return key, after[1:]
        return None
    for idx, ch in enumerate(content):
        if ch == "#" and idx > 0 and content[idx - 1] == " ":
            return None
        if ch == ":" and (idx + 1 == len(content) or content[idx + 1] == " "):
            raw = content[:idx].rstrip(_WS)
            if not raw:
                return None
            if raw[0] in _KEY_START_REFUSED:
                raise YamlSubsetError(line, f"unsupported key syntax {raw[:20]!r}")
            _key_span(idx, line)
            return _resolve_plain(raw, line), content[idx + 1 :]
    return None


def load_yaml(text: str) -> Any:
    """Parse one YAML document in the supported subset (see the module docstring)."""
    # Built first: near the recursion limit, constructing it later would itself overflow.
    # From here on, only YamlSubsetError leaves this function.
    stack_error = YamlSubsetError(0, "nesting ran out of Python stack")
    try:
        parser = _Parser(text)
        value = parser.document()
        # PyYAML needs about 2.15 levels of Python stack per nested collection plus about
        # 15 (measured for block, compact, flow and mixed nesting on CPython 3.11 to
        # 3.14). With a deep caller it can run out where the subset did not, so refuse
        # unless the stack still has room for a generous bound on that need.
        room = _stack_has_room(3 * parser.max_depth + 50)
    except RecursionError:
        # The caller's own stack was already deep; the line is not known.
        raise stack_error from None
    if not room:
        raise YamlSubsetError(0, "nesting too deep for the remaining Python stack")
    return value


def _stack_has_room(levels: int) -> bool:
    """Whether ``levels`` more nested Python calls fit under the recursion limit.

    Probing measures the real remaining budget. Counting frames does not: a caller that
    recurses through ``__call__`` uses more budget than its frame chain shows.
    """

    def down(k: int) -> bool:
        return down(k - 1) if k else True

    try:
        return down(levels)
    except RecursionError:
        return False


@dataclass(frozen=True, slots=True)
class Frontmatter:
    meta: dict[str, Any]
    body: str


def parse_frontmatter(text: str) -> Frontmatter:
    """Split ``---``-fenced YAML frontmatter from a document body.

    A document without a leading ``---`` line has empty ``meta``. An unterminated fence,
    or frontmatter that is not a mapping, raises ``YamlSubsetError``.
    """
    src = text[1:] if text.startswith("\ufeff") else text
    lines = src.splitlines(keepends=True)
    if not lines or lines[0].rstrip("\r\n") != "---":
        return Frontmatter({}, text)
    for idx in range(1, len(lines)):
        if lines[idx].rstrip("\r\n") in ("---", "..."):
            meta = load_yaml("".join(lines[1:idx]))
            if meta is None:
                meta = {}
            if not isinstance(meta, dict):
                raise YamlSubsetError(2, "frontmatter is not a mapping")
            return Frontmatter(meta, "".join(lines[idx + 1 :]))
    raise YamlSubsetError(1, "frontmatter has no closing '---' line")
