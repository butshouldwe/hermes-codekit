"""``codekit.hermes.kanban`` against Hermes's own resolver and schema."""

from __future__ import annotations

import importlib
import itertools
import json
from pathlib import Path

import pytest

from codekit.hermes import kanban

pytestmark = pytest.mark.contract

ENV = (
    "HERMES_KANBAN_DB",
    "HERMES_KANBAN_BOARD",
    "HERMES_KANBAN_TASK",
    "HERMES_DELEGATED_CHILD_CONTEXT",
    "HERMES_KANBAN_HOME",
)


@pytest.fixture
def root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    for var in ENV:
        monkeypatch.delenv(var, raising=False)
    r = tmp_path / "root"
    for slug, archived in (("live", False), ("old", True)):
        d = r / "kanban" / "boards" / slug
        d.mkdir(parents=True)
        (d / "board.json").write_text(json.dumps({"archived": archived}))
    (r / "kanban" / "boards" / "stub").mkdir()
    monkeypatch.setenv("HERMES_KANBAN_HOME", str(r))
    return r


CASES = list(
    itertools.product(
        [None, "", "/pinned/kanban.db"],  # HERMES_KANBAN_DB
        [None, "live", "OLD", "stub", "ghost", "bad slug"],  # HERMES_KANBAN_BOARD
        [None, "live", "old", "stub", "\ufeffLive\n"],  # current file
        [None, "live", "default"],  # explicit board
        [None, "t_1"],  # HERMES_KANBAN_TASK
    )
)


@pytest.mark.parametrize(("pin", "env_board", "current", "explicit", "task"), CASES)
def test_board_path_matches_hermes(
    root: Path,
    monkeypatch: pytest.MonkeyPatch,
    pin: str | None,
    env_board: str | None,
    current: str | None,
    explicit: str | None,
    task: str | None,
) -> None:
    kb = importlib.import_module("hermes_cli.kanban_db")
    for var, value in (
        ("HERMES_KANBAN_DB", pin),
        ("HERMES_KANBAN_BOARD", env_board),
        ("HERMES_KANBAN_TASK", task),
    ):
        if value is not None:
            monkeypatch.setenv(var, value)
    cur = root / "kanban" / "current"
    if current is not None:
        cur.write_text(current, encoding="utf-8")
    assert kanban.board_db(explicit) == kb.kanban_db_path(board=explicit)


def test_profile_home_resolves_to_its_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    kb = importlib.import_module("hermes_cli.kanban_db")
    for var in ENV:
        monkeypatch.delenv(var, raising=False)
    for home in (tmp_path / "custom" / "profiles" / "p1", tmp_path / "plain"):
        monkeypatch.setenv("HERMES_HOME", str(home))
        assert kanban.hermes_root() == kb.kanban_home()


def test_reads_a_board_hermes_wrote(root: Path) -> None:
    kb = importlib.import_module("hermes_cli.kanban_db")
    connect = importlib.import_module("hermes_cli.kanban_db_connect").connect
    db = root / "kanban.db"
    conn = connect(db)
    try:
        parent = kb.create_task(conn, title="parent", assignee="worker", priority=3)
        child = kb.create_task(conn, title="child", parents=[parent])
        kb.add_comment(conn, child, "worker", "first note")
    finally:
        conn.close()
    board = kanban.Board(path=db)
    by_id = {t.id: t for t in board.tasks()}
    assert by_id[parent].assignee == "worker" and by_id[parent].priority == 3
    assert by_id[child].status == "todo"
    assert board.parents(child) == [parent]
    assert [c.body for c in board.comments(child)] == ["first note"]
