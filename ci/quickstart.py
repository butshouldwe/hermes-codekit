"""Run the README quickstart against an installed hermes-codekit.

CI builds the wheel, installs it in a fresh virtual environment and runs this
script from outside the checkout, so the import resolves to the installed
package, exactly as it would for a first-time user.
"""

import contextlib
import io
import pathlib
import sys

MARKER = "<!-- quickstart:"
EXPECTED = "{'name': 'demo', 'tags': ['cli', 'yaml']}\nstatus: final\n0\n"


def quickstart(readme: str) -> str:
    after = readme.split(MARKER, 1)[1]
    block = after.split("```python\n", 1)[1]
    return block.split("```", 1)[0]


def main() -> int:
    import codekit

    root = pathlib.Path(sys.argv[1]).resolve()
    where = pathlib.Path(codekit.__file__).resolve()
    if root in where.parents:
        print(f"codekit imported from the checkout ({where}), not the installed wheel")
        return 1
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        exec(compile(quickstart((root / "README.md").read_text()), "README quickstart", "exec"), {})
    if out.getvalue() != EXPECTED:
        print(f"quickstart printed {out.getvalue()!r}, expected {EXPECTED!r}")
        return 1
    print(f"quickstart ok with codekit {codekit.__version__} from {where.parent}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
