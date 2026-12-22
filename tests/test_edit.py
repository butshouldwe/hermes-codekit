import errno
import os
import warnings
from pathlib import Path

import pytest

import codekit.backend as backend_module
from codekit.backend import Backend, LocalBackend
from codekit.edit import EditResult, apply_replacements, occurrences, replace_once
from codekit.errors import AnchorError, EditError


def test_occurrences_counts_overlapping_matches() -> None:
    assert "aaa".count("aa") == 1  # the hand-written check this replaces
    assert occurrences("aaa", "aa") == 2


def test_overlapping_anchor_is_ambiguous() -> None:
    with pytest.raises(AnchorError) as info:
        apply_replacements("aaa", [("aa", "b")])
    assert info.value.count == 2


def test_missing_anchor_names_the_pair() -> None:
    with pytest.raises(AnchorError, match="replacement 1: anchor 'zz' not found"):
        apply_replacements("abc", [("a", "A"), ("zz", "y")])


def test_pairs_apply_in_order_to_the_evolving_text() -> None:
    assert apply_replacements("one two", [("one", "three"), ("three two", "done")]) == "done"


def test_empty_anchor_is_rejected() -> None:
    with pytest.raises(AnchorError):
        apply_replacements("abc", [("", "x")])


def test_replace_once_keeps_crlf_and_final_newline(tmp_path: Path) -> None:
    f = tmp_path / "a.txt"
    f.write_bytes(b"alpha\r\nbeta\r\n")
    res = replace_once(f, [("beta", "gamma")])
    assert f.read_bytes() == b"alpha\r\ngamma\r\n"
    assert res.changed and "+gamma" in res.diff


def test_replace_once_is_all_or_nothing(tmp_path: Path) -> None:
    f = tmp_path / "a.txt"
    f.write_text("x = 1\ny = 2\n")
    with pytest.raises(AnchorError):
        replace_once(f, [("x = 1", "x = 9"), ("missing", "q")])
    assert f.read_text() == "x = 1\ny = 2\n"


def test_identity_edit_does_not_write(tmp_path: Path) -> None:
    f = tmp_path / "a.txt"
    f.write_text("same\n")
    before = f.stat().st_mtime_ns
    assert not replace_once(f, [("same", "same")]).changed
    assert f.stat().st_mtime_ns == before


def test_local_edit_does_not_lint(tmp_path: Path) -> None:
    f = tmp_path / "settings.json"
    f.write_text('{"enabled": true}\n')
    with warnings.catch_warnings(record=True) as seen:
        warnings.simplefilter("always")
        result = replace_once(f, [("true", "")], backend=LocalBackend())
    assert f.read_text() == '{"enabled": }\n'
    assert not seen
    empty = EditResult(str(f), True, result.diff)
    assert result == empty
    assert (empty.lint, empty.diagnostics, empty.warning, empty.extra) == (None, None, None, {})
    assert hash(result) == hash(empty)


def test_backend_that_returns_none_still_works(tmp_path: Path) -> None:
    class OldBackend(LocalBackend):
        def write_text(self, path: Path, text: str, *, expect: str | None = None) -> None:
            super().write_text(path, text, expect=expect)

    backend: Backend = OldBackend()
    f = tmp_path / "notes.txt"
    f.write_text("old\n")
    result = replace_once(f, [("old", "new")], backend=backend)
    assert f.read_text() == "new\n"
    assert result == EditResult(str(f), True, result.diff)


def test_non_utf8_file_is_refused(tmp_path: Path) -> None:
    f = tmp_path / "bin"
    f.write_bytes(b"\xff\xfe")
    with pytest.raises(EditError, match="not UTF-8"):
        replace_once(f, [("a", "b")])


def test_local_write_keeps_file_mode(tmp_path: Path) -> None:
    f = tmp_path / "run.sh"
    f.write_text("echo a\n")
    f.chmod(0o755)
    replace_once(f, [("a", "b")])
    assert f.stat().st_mode & 0o777 == 0o755


def test_local_write_keeps_a_change_made_after_its_snapshot_check(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Round 2 F1 (P0): another writer lands after the compare, here at the fsync of the
    # staged file. The swap shows the displaced bytes, so the edit is undone and refused.
    f = tmp_path / "race.txt"
    f.write_text("old\n")
    real_fsync = os.fsync

    def fsync(fd: int) -> None:
        real_fsync(fd)
        f.write_text("concurrent writer\n")

    monkeypatch.setattr(os, "fsync", fsync)
    with pytest.raises(EditError, match="changed on disk"):
        replace_once(f, [("old", "new")])
    assert f.read_text() == "concurrent writer\n"
    assert sorted(p.name for p in tmp_path.iterdir()) == ["race.txt"]


def test_local_write_keeps_both_versions_when_a_third_writer_lands_mid_swap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A second writer changes the file before the swap and a third replaces it before
    # the swap back. Nothing anyone wrote may be deleted.
    f = tmp_path / "race.txt"
    f.write_text("old\n")
    real_fsync, real_exchange = os.fsync, backend_module._exchange
    calls: list[str] = []

    def fsync(fd: int) -> None:
        real_fsync(fd)
        f.write_text("second\n")

    def exchange(a: str, b: str) -> None:
        real_exchange(a, b)
        calls.append(a)
        if len(calls) == 1:
            third = tmp_path / "third.tmp"
            third.write_text("third\n")
            os.replace(third, f)

    monkeypatch.setattr(os, "fsync", fsync)
    monkeypatch.setattr(backend_module, "_exchange", exchange)
    with pytest.raises(EditError, match="kept at") as info:
        replace_once(f, [("old", "new")])
    kept = Path(str(info.value).split("kept at ", 1)[1].split(";", 1)[0])
    assert f.read_text() == "second\n"
    assert kept.read_text() == "third\n"


def test_local_snapshot_write_refuses_without_an_atomic_exchange(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A filesystem or platform without RENAME_EXCHANGE cannot bind the write to the
    # snapshot, so the edit is refused rather than done unbound.
    f = tmp_path / "f.txt"
    f.write_text("old\n")

    def unsupported(a: str, b: str) -> None:
        raise OSError(errno.EINVAL, "Invalid argument")

    monkeypatch.setattr(backend_module, "_exchange", unsupported)
    with pytest.raises(EditError, match="atomic exchange"):
        replace_once(f, [("old", "new")])
    assert f.read_text() == "old\n"
    assert sorted(p.name for p in tmp_path.iterdir()) == ["f.txt"]


def test_local_write_through_a_symlink_edits_the_target_and_keeps_the_link(
    tmp_path: Path,
) -> None:
    # CLAUDE.md -> AGENTS.md is a fleet pattern. Hermes's write_file writes through the
    # link; the local backend must too, rather than replace the link with a file.
    real = tmp_path / "AGENTS.md"
    real.write_text("old\n")
    link = tmp_path / "CLAUDE.md"
    link.symlink_to("AGENTS.md")
    replace_once(link, [("old", "new")])
    assert link.is_symlink() and os.readlink(link) == "AGENTS.md"
    assert real.read_text() == "new\n"


@pytest.mark.parametrize("kind", ["directory", "symlink"])
def test_local_write_refuses_when_the_target_stops_being_a_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    # The swap displaces whatever is at the name. A directory or link put there mid-edit
    # is swapped back and kept, never deleted or replaced by the edit.
    f = tmp_path / "f.txt"
    f.write_text("old\n")
    (tmp_path / "elsewhere.txt").write_text("old\n")
    real_fsync = os.fsync

    def fsync(fd: int) -> None:
        real_fsync(fd)
        f.unlink()
        if kind == "directory":
            f.mkdir()
        else:
            f.symlink_to("elsewhere.txt")

    monkeypatch.setattr(os, "fsync", fsync)
    with pytest.raises(EditError, match="changed on disk"):
        replace_once(f, [("old", "new")])
    assert f.is_dir() if kind == "directory" else os.readlink(f) == "elsewhere.txt"
    assert (tmp_path / "elsewhere.txt").read_text() == "old\n"
    assert sorted(p.name for p in tmp_path.iterdir()) == ["elsewhere.txt", "f.txt"]


def test_local_write_keeps_displaced_bytes_when_interrupted_mid_swap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # An interrupt after the swap, before the check, must not delete what was displaced.
    f = tmp_path / "f.txt"
    f.write_text("old\n")

    def interrupted(path: str) -> bytes | None:
        raise KeyboardInterrupt

    monkeypatch.setattr(backend_module, "_regular_bytes", interrupted)
    with pytest.raises(KeyboardInterrupt):
        replace_once(f, [("old", "new")])
    kept = [p for p in tmp_path.iterdir() if p.name != "f.txt"]
    assert len(kept) == 1 and kept[0].read_text() == "old\n"


def _tree(root: Path) -> dict[str, str]:
    """Every entry under ``root``: file bytes, link targets, or ``dir``."""
    out: dict[str, str] = {}
    for p in sorted(root.rglob("*")):
        key = str(p.relative_to(root))
        if p.is_symlink():
            out[key] = "-> " + os.readlink(p)
        elif p.is_dir():
            out[key] = "dir"
        else:
            out[key] = p.read_text()
    return out


@pytest.mark.parametrize(
    ("spelling", "error"),
    [
        ("dangling", FileNotFoundError),
        ("loop", OSError),
        ("nul", ValueError),
        ("directory", IsADirectoryError),
        ("missing", FileNotFoundError),
    ],
)
def test_local_edit_refuses_path_spellings_before_any_write(
    tmp_path: Path, spelling: str, error: type[Exception]
) -> None:
    # Path rules: each of these fails at replace_once's first read, so the backend never
    # resolves or stages anything, and nothing under the root changes.
    (tmp_path / "real.txt").write_text("old\n")
    (tmp_path / "dangling").symlink_to("nowhere.txt")
    (tmp_path / "loop-a").symlink_to("loop-b")
    (tmp_path / "loop-b").symlink_to("loop-a")
    (tmp_path / "directory").mkdir()
    target = {
        "dangling": tmp_path / "dangling",
        "loop": tmp_path / "loop-a",
        "nul": Path(str(tmp_path / "real.txt") + "\0x"),
        "directory": tmp_path / "directory",
        "missing": tmp_path / "missing.txt",
    }[spelling]
    before = _tree(tmp_path)
    with pytest.raises(error):
        replace_once(target, [("old", "new")])
    assert _tree(tmp_path) == before


@pytest.mark.parametrize("spelling", ["intermediate-symlink", "dot-dot", "relative"])
def test_local_edit_follows_path_spellings_to_one_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, spelling: str
) -> None:
    # Path rules: spellings that name one existing regular file edit that file in place
    # of its directory entry; links stay links and nothing else under the root changes.
    real_dir = tmp_path / "real"
    real_dir.mkdir()
    (real_dir / "f.txt").write_text("old\n")
    (tmp_path / "linked").symlink_to("real")
    (tmp_path / "sub").mkdir()
    monkeypatch.chdir(tmp_path)
    target = {
        "intermediate-symlink": tmp_path / "linked" / "f.txt",
        "dot-dot": tmp_path / "sub" / ".." / "real" / "f.txt",
        "relative": Path("real/f.txt"),
    }[spelling]
    before = _tree(tmp_path)
    replace_once(target, [("old", "new")])
    after = _tree(tmp_path)
    assert after.pop("real/f.txt") == "new\n" and before.pop("real/f.txt") == "old\n"
    assert after == before


def test_local_write_keeps_displaced_bytes_when_interrupted_at_the_exchange_return(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Regression: a concurrent writer lands after the check, then an interrupt
    # arrives as the exchange returns. The displaced bytes must survive somewhere.
    f = tmp_path / "f.txt"
    f.write_text("old\n")
    real_fsync, real_exchange = os.fsync, backend_module._exchange

    def fsync(fd: int) -> None:
        real_fsync(fd)
        f.write_text("concurrent\n")

    def exchange(a: str, b: str) -> None:
        real_exchange(a, b)
        raise KeyboardInterrupt

    monkeypatch.setattr(os, "fsync", fsync)
    monkeypatch.setattr(backend_module, "_exchange", exchange)
    with pytest.raises(KeyboardInterrupt):
        replace_once(f, [("old", "new")])
    contents = sorted(p.read_text() for p in tmp_path.iterdir())
    assert "concurrent\n" in contents
