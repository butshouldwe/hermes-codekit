import importlib.util
import subprocess
import sys
from pathlib import Path
from types import ModuleType

import pytest

import codekit

ROOT = Path(__file__).resolve().parent.parent


def _load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("check_version", ROOT / "ci" / "check_version.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


cv = _load()


def test_shipped_change_without_a_raise_is_refused() -> None:
    reason = cv.problem(["src/codekit/data.py"], (0, 1, 0), (0, 1, 0))
    assert reason is not None and "__version__ is 0.1.0" in reason


def test_lower_version_is_refused() -> None:
    assert cv.problem(["src/codekit/data.py"], (0, 2, 0), (0, 1, 9)) is not None


@pytest.mark.parametrize("head", [(0, 1, 1), (0, 2, 0), (1, 0, 0)])
def test_any_raise_passes(head: tuple[int, int, int]) -> None:
    assert cv.problem(["src/codekit/data.py"], (0, 1, 0), head) is None


def test_change_outside_src_needs_no_raise() -> None:
    assert cv.problem(["README.md", "tests/test_x.py", "ci/x.py"], (0, 1, 0), (0, 1, 0)) is None


def test_versions_compare_as_numbers_not_text() -> None:
    base = cv.parse_version('__version__ = "0.9.0"\n')
    head = cv.parse_version('__version__ = "0.10.0"\n')
    assert base == (0, 9, 0) and head == (0, 10, 0)
    assert cv.problem(["src/codekit/run.py"], base, head) is None


@pytest.mark.parametrize(
    "source",
    ['__version__ = "0.1"\n', '__version__ = "0.1.0rc1"\n', "", '__version__ = "1.0.0"\n' * 2],
)
def test_unparseable_version_is_an_error(source: str) -> None:
    with pytest.raises(ValueError, match="exactly once"):
        cv.parse_version(source)


def test_the_package_version_is_parseable_and_matches_the_package() -> None:
    text = (ROOT / cv.VERSION_FILE).read_text()
    assert ".".join(map(str, cv.parse_version(text))) == codekit.__version__


def test_against_a_real_repository(tmp_path: Path) -> None:
    def git(*args: str) -> None:
        subprocess.run(["git", "-C", str(tmp_path), *args], check=True, capture_output=True)

    init = tmp_path / "src" / "codekit" / "__init__.py"
    init.parent.mkdir(parents=True)
    init.write_text('__version__ = "0.1.0"\n')
    git("init", "-q")
    git(
        "-c",
        "user.name=t",
        "-c",
        "user.email=t@example.com",
        "commit",
        "-qm",
        "base",
        "--allow-empty",
    )
    git("add", ".")
    git("-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-qm", "v")
    git("tag", "base")
    (init.parent / "data.py").write_text("x = 1\n")
    git("add", ".")
    git("-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-qm", "change")

    def run() -> subprocess.CompletedProcess[str]:
        script = str(ROOT / "ci" / "check_version.py")
        return subprocess.run(
            [sys.executable, script, "base"], cwd=tmp_path, capture_output=True, text=True
        )

    refused = run()
    assert refused.returncode == 1 and "Raise it in" in refused.stdout

    init.write_text('__version__ = "0.1.1"\n')
    git("add", ".")
    git("-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-qm", "bump")
    passed = run()
    assert passed.returncode == 0 and "0.1.0 -> 0.1.1" in passed.stdout
