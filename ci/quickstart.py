"""Run the README quickstart against an installed hermes-codekit.

CI builds the wheel, installs it in a fresh virtual environment and runs this
script with that environment's interpreter, from outside the checkout. The
quickstart runs in a child process of the same interpreter, so an early exit or
a write that skips ``sys.stdout`` cannot hide from the check: the child must exit
0, print nothing on stderr, and its stdout bytes must equal ``EXPECTED``.

usage: python ci/quickstart.py CHECKOUT
"""

import os
import pathlib
import subprocess
import sys
import tempfile

MARKER = "<!-- quickstart:"
EXPECTED = b"{'name': 'demo', 'tags': ['cli', 'yaml']}\nstatus: final\n0\n"


def quickstart(readme: str) -> str:
    after = readme.split(MARKER, 1)[1]
    block = after.split("```python\n", 1)[1]
    return block.split("```", 1)[0]


def child(code: str, cwd: str) -> subprocess.CompletedProcess[bytes]:
    env = {k: v for k, v in os.environ.items() if not k.startswith("PYTHON")}
    return subprocess.run(
        [sys.executable, "-I", "-c", code], cwd=cwd, env=env, capture_output=True, timeout=120
    )


def main() -> int:
    root = pathlib.Path(sys.argv[1]).resolve()
    code = quickstart((root / "README.md").read_text(encoding="utf-8"))
    with tempfile.TemporaryDirectory() as cwd:
        where = child("import codekit; print(codekit.__file__)", cwd)
        if where.returncode != 0:
            print(f"codekit is not installed for {sys.executable}: {where.stderr.decode()}")
            return 1
        path = pathlib.Path(where.stdout.decode().strip()).resolve()
        if root in path.parents:
            print(f"codekit imported from the checkout ({path}), not the installed wheel")
            return 1
        run = child(code, cwd)
    if run.returncode != 0 or run.stderr or run.stdout != EXPECTED:
        print(f"quickstart exit {run.returncode}")
        print(f"stdout {run.stdout!r}, expected {EXPECTED!r}")
        print(f"stderr {run.stderr!r}")
        return 1
    print(f"quickstart ok with the codekit installed at {path.parent}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
