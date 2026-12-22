"""Property of the successful write reply: project known fields, lose no values."""

import os
import random
import sys
from collections.abc import Mapping
from pathlib import Path

from codekit.backend import LocalBackend
from codekit.edit import replace_once
from codekit.run import RunResult


class MetadataBackend:
    def __init__(self, metadata: Mapping[str, object]) -> None:
        self.local = LocalBackend()
        self.metadata = metadata

    name = "metadata"

    def run(
        self, command: str, *, cwd: str | None, timeout: float | None, exact: bool
    ) -> RunResult:
        return self.local.run(command, cwd=cwd, timeout=timeout, exact=exact)

    def write_text(
        self, path: Path, text: str, *, expect: str | None = None
    ) -> Mapping[str, object]:
        self.local.write_text(path, text, expect=expect)
        return self.metadata


def test_write_metadata_projection(tmp_path: Path) -> None:
    seed = int(os.environ.get("CODEKIT_EDIT_PROP_SEED", str(random.SystemRandom().getrandbits(64))))
    count = int(os.environ.get("CODEKIT_EDIT_PROP_CASES", "60"))
    print(f"CODEKIT_EDIT_PROP_SEED={seed} CODEKIT_EDIT_PROP_CASES={count}", file=sys.stderr)
    assert count >= 30
    rng = random.Random(seed)
    case_counts = [0, 0, 0]
    path = tmp_path / "file.txt"
    alphabet = "azé٣²😀\x00\r\n\u2028"
    verdict = os.environ.get("CODEKIT_EDIT_PROP_VERDICT")
    for index in range(count):
        kind = index % 3
        case_counts[kind] += 1
        text = "".join(rng.choices(alphabet, k=rng.randint(1, 20)))
        extras: dict[str, object] = {
            "bytes_written": 3,
            f"hook:{text}": [text, None, {"preserve": True}],
        }
        reply = dict(extras)
        expected_lint = None
        expected_warning = None
        if kind == 0:
            expected_lint = {"status": "ok", "output": text}
            expected_warning = text
            reply.update(lint=expected_lint, warning=expected_warning, lsp_diagnostics="")
        elif kind == 1:
            # A result hook can return values that do not match the documented field types.
            malformed = {"lint": text, "warning": False, "lsp_diagnostics": [text]}
            extras.update(malformed)
            reply.update(malformed)
        original = dict(reply)
        path.write_bytes(b"old")
        result = replace_once(path, [("old", "new")], backend=MetadataBackend(reply))
        observed = (result.lint, result.extra, result.warning, result.diagnostics, reply)
        expected = (expected_lint, extras, expected_warning, "" if kind == 0 else None, original)
        if verdict and (observed != expected or path.read_bytes() != b"new"):
            with Path(verdict).open("x") as stream:
                stream.write(f"fail case {index} shape {kind}\n")
        assert path.read_bytes() == b"new"
        assert observed == expected
    assert min(case_counts) >= count // 3
    if verdict:
        with Path(verdict).open("x") as stream:
            stream.write(f"pass {count}\n")
