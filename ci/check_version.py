"""Refuse a change to src/ that does not raise the package version.

pip compares versions, not commits: if two revisions both say 0.1.0,
`pip install --upgrade` keeps whichever is installed. So every change to the
shipped code must raise ``__version__``.

Usage: python3 ci/check_version.py BASE_REF
Compares the working tree's HEAD with BASE_REF, tree to tree. Exit 0 when the
version rule holds, 1 with a reason when it does not.
"""

from __future__ import annotations

import re
import subprocess
import sys

VERSION_FILE = "src/codekit/__init__.py"
_VERSION = re.compile(r'^__version__ = "(\d+)\.(\d+)\.(\d+)"$', re.M)


def parse_version(source: str) -> tuple[int, int, int]:
    """Read ``__version__`` from the package's ``__init__.py`` text."""
    found = _VERSION.findall(source)
    if len(found) != 1:
        raise ValueError(f'{VERSION_FILE} must set __version__ = "X.Y.Z" exactly once')
    major, minor, patch = found[0]
    return int(major), int(minor), int(patch)


def problem(
    changed: list[str], base: tuple[int, int, int], head: tuple[int, int, int]
) -> str | None:
    """Return why the change breaks the rule, or None when it holds."""
    shipped = [p for p in changed if p.startswith("src/")]
    if not shipped:
        return None
    if head > base:
        return None
    shown = ".".join(map(str, head))
    return (
        f"{len(shipped)} file(s) under src/ changed but __version__ is {shown}, "
        f"not above {'.'.join(map(str, base))}. Raise it in {VERSION_FILE}."
    )


def _git(*args: str) -> str:
    return subprocess.run(["git", *args], check=True, capture_output=True, text=True).stdout


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print(__doc__, file=sys.stderr)
        return 2
    base_ref = argv[1]
    changed = _git("diff", "--name-only", base_ref, "HEAD").splitlines()
    base = parse_version(_git("show", f"{base_ref}:{VERSION_FILE}"))
    head = parse_version(_git("show", f"HEAD:{VERSION_FILE}"))
    reason = problem(changed, base, head)
    if reason:
        print(f"version check: {reason}")
        return 1
    print(f"version check: ok ({'.'.join(map(str, base))} -> {'.'.join(map(str, head))})")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
