import subprocess
from pathlib import Path

import pytest

from codekit.errors import CommandError, ToolError
from codekit.git import Git, blob_sha1, hash_file, parse_status_z


def git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), *args], check=True, capture_output=True, text=True
    ).stdout


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    r = tmp_path / "repo"
    subprocess.run(["git", "init", "-q", "-b", "main", str(r)], check=True)
    git(r, "config", "user.email", "t@example.invalid")
    git(r, "config", "user.name", "t")
    git(r, "config", "commit.gpgsign", "false")
    (r / "a.txt").write_text("a\n")
    git(r, "add", "a.txt")
    git(r, "commit", "-qm", "init")
    return r


def test_parse_status_handles_renames_spaces_and_untracked() -> None:
    raw = "R  new name.txt\0old name.txt\0 M mod.py\0?? dir/\0"
    got = parse_status_z(raw)
    assert [(e.index, e.worktree, e.path, e.orig_path) for e in got] == [
        ("R", " ", "new name.txt", "old name.txt"),
        (" ", "M", "mod.py", None),
        ("?", "?", "dir/", None),
    ]
    assert got[2].untracked


@pytest.mark.parametrize("raw", ["XY\0", "R  only\0", "MMnospace\0"])
def test_parse_status_refuses_malformed_records(raw: str) -> None:
    with pytest.raises(ValueError):
        parse_status_z(raw)


def test_blob_sha1_matches_git_hash_object(tmp_path: Path) -> None:
    f = tmp_path / "x.bin"
    f.write_bytes(b"\x00binary\nline\r\n")
    # Older git (2.39) refuses hash-object outside a repository.
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    want = subprocess.run(
        ["git", "-C", str(tmp_path), "hash-object", "--no-filters", "x.bin"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    assert hash_file(f) == want == blob_sha1(f.read_bytes())


def test_status_rename_and_ahead_behind(repo: Path) -> None:
    g = Git(repo)
    git(repo, "mv", "a.txt", "b c.txt")
    (repo / "new.txt").write_text("n\n")
    entries = {e.path: e for e in g.status()}
    assert entries["b c.txt"].orig_path == "a.txt"
    assert entries["new.txt"].untracked
    git(repo, "commit", "-qm", "rename")
    assert g.ahead_behind("HEAD~1") == (1, 0)
    assert g.changed_files("HEAD~1") == ["a.txt", "b c.txt"]
    assert g.show("HEAD~1", "a.txt") == "a\n"
    assert g.rev_parse() == git(repo, "rev-parse", "HEAD").strip()


def test_show_refuses_invalid_utf8(repo: Path) -> None:
    (repo / "a.txt").write_bytes(b"\xff")
    git(repo, "commit", "-qam", "invalid text")
    with pytest.raises(ToolError, match="not UTF-8"):
        Git(repo).show("HEAD", "a.txt")
    assert "ToolError" in (Git.show.__doc__ or "")


def test_git_failure_is_typed(repo: Path) -> None:
    with pytest.raises(CommandError):
        Git(repo).rev_parse("no-such-ref")


def test_status_keeps_a_carriage_return_in_a_path(repo: Path) -> None:
    # F5: a path containing CR must not come back as LF.
    (repo / "a\rb").write_text("x\n")
    assert [e.path for e in Git(repo).status()] == ["a\rb"]
