"""Seeded JSON oracle and construction labels for complete and near-match notices."""

import json
import os
import random
import sys
from pathlib import Path

from codekit.data import loads_json, loads_json_stream
from codekit.errors import JsonError

_ALPHABET = 'a"\\\x00\t\r\n\v😀٣²\u2028é'
_NEAR_MATCHES = (
    ("\n\n... [", "\n... ["),
    ("] ...\n\n", "] ...\n"),
    ("\n\n", "\r\n\r\n"),
    (" TRUNCATED - ", " truncated - "),
    (" omitted out of ", " removed out of "),
    (" total] ...", " total] .."),
    ("OUTPUT", "OTHER"),
    ("chars", "words"),
    ("1,234", "1234"),
    ("1,234", "\u0660,\u0662\u0663\u0664"),
    ("1,234", "0,234"),
    ("50,000", "50,00"),
)


def _verdict(line: str) -> None:
    if path := os.environ.get("CODEKIT_JSON_PROP_VERDICT"):
        with Path(path).open("x", encoding="utf-8") as stream:
            stream.write(line + "\n")


def test_json_truncation_contract() -> None:
    seed = int(os.environ.get("CODEKIT_JSON_PROP_SEED", str(random.SystemRandom().getrandbits(64))))
    count = int(os.environ.get("CODEKIT_JSON_PROP_CASES", "1200"))
    print(f"CODEKIT_JSON_PROP_SEED={seed} CODEKIT_JSON_PROP_CASES={count}", file=sys.stderr)
    assert count >= 4 * len(_NEAR_MATCHES)
    rng = random.Random(seed)
    coverage = [0, 0, 0, 0]
    for i in range(count):
        kind, turn = i % len(coverage), i // len(coverage)
        coverage[kind] += 1
        label, unit = (("OUTPUT", "chars"), ("OUTPUT", "bytes"), ("MCP RESULT", "chars"))[turn % 3]
        omitted = 1_234 if kind == 2 else rng.randint(1, 3_000_000)
        total = 50_000 if kind == 2 else omitted + rng.randint(1, 100_000)
        notice = (
            f"\n\n... [{label} TRUNCATED - {omitted:,} {unit} "
            f"omitted out of {total:,} total] ...\n\n"
        )
        noise = "".join(rng.choices(_ALPHABET, k=rng.randint(1, 20)))
        if kind == 0:
            # Use escaped pieces, the whole notice as data, and notice words by themselves.
            a, b = sorted(rng.choices(range(len(notice) + 1), k=2))
            value: object = {notice[a:b]: [notice, noise, None, True, rng.randrange(100)]}
            encoded = json.dumps(value, ensure_ascii=rng.choice([True, False]), indent=2)
            expected = json.loads(encoded)
            assert expected == value
        elif kind == 1:
            value = rng.choice([None, False, rng.randint(-100, 100), rng.random(), noise, []])
            encoded = "\t \r\n" + json.dumps(value) + "\n"
            expected = json.loads(encoded)
            assert expected == value
        else:
            if kind == 2:
                old, new = _NEAR_MATCHES[turn % len(_NEAR_MATCHES)]
                notice = notice.replace(label, "OUTPUT", 1).replace(unit, "chars", 1)
                assert old in notice
                notice = notice.replace(old, new, 1)
            # Rotate placement at the start, middle and end of a string value or key.
            field = json.dumps(noise)[1:-1]
            left, right = (("", field), (field, field), (field, ""))[turn % 3]
            token = f'"{left}{notice}{right}"'
            encoded = token if turn % 2 else "{" + token + ":null}"
            expected = json.loads(encoded, strict=False)
            try:
                json.loads(encoded)
            except json.JSONDecodeError:
                pass
            else:
                raise AssertionError("raw notice fixture must be outside strict JSON")
        bom = "\ufeff" if rng.choice([True, False]) else ""
        text = bom + encoded
        raw = text.encode() if rng.choice([True, False]) else text
        for parser, wanted, document in (
            (loads_json, expected, None),
            (loads_json_stream, [expected], 0),
        ):
            try:
                result = parser(raw)
            except JsonError as exc:
                reason = (
                    f"Hermes truncated output ({omitted:,} {unit} omitted out of {total:,} total); "
                    "rerun the command in smaller batches before parsing"
                )
                if document is not None:
                    reason = f"document {document}: {reason}"
                ok = kind == 3 and (exc.reason, exc.doc, exc.pos, exc.document) == (
                    reason,
                    text,
                    text.index(notice) + 2,
                    document,
                )
            else:
                ok = kind != 3 and result == wanted
            if not ok:
                _verdict(f"fail case {i} kind {kind} {parser.__name__}")
            assert ok, (i, kind, parser.__name__, raw)
    assert min(coverage) >= count // len(coverage)
    _verdict(f"pass {count}")


if __name__ == "__main__":
    test_json_truncation_contract()
