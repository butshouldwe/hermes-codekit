import json
import sqlite3
from pathlib import Path

import pytest

from codekit.errors import KanbanError
from codekit.hermes import kanban

SCHEMA = """
CREATE TABLE tasks (id TEXT PRIMARY KEY, title TEXT NOT NULL, body TEXT, assignee TEXT,
  status TEXT NOT NULL, priority INTEGER DEFAULT 0, created_by TEXT,
  created_at INTEGER NOT NULL, started_at INTEGER, completed_at INTEGER,
  workspace_kind TEXT NOT NULL DEFAULT 'scratch', workspace_path TEXT, branch_name TEXT,
  result TEXT, session_id TEXT);
CREATE TABLE task_links (parent_id TEXT NOT NULL, child_id TEXT NOT NULL,
  PRIMARY KEY (parent_id, child_id));
CREATE TABLE task_comments (id INTEGER PRIMARY KEY AUTOINCREMENT, task_id TEXT NOT NULL,
  author TEXT NOT NULL, body TEXT NOT NULL, created_at INTEGER NOT NULL);
"""


@pytest.fixture
def clean_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    for var in (
        "HERMES_KANBAN_DB",
        "HERMES_KANBAN_BOARD",
        "HERMES_KANBAN_TASK",
        "HERMES_DELEGATED_CHILD_CONTEXT",
        "HERMES_HOME",
    ):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("HERMES_KANBAN_HOME", str(tmp_path))
    return tmp_path


def make_board(root: Path, slug: str, *, archived: bool = False) -> None:
    d = root / "kanban" / "boards" / slug
    d.mkdir(parents=True)
    (d / "board.json").write_text(json.dumps({"archived": archived}))


def test_resolution_order(clean_env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = clean_env
    assert kanban.board_db() == root / "kanban.db"
    make_board(root, "fleet")
    (root / "kanban" / "current").write_text("fleet\n")
    assert kanban.board_db() == root / "kanban/boards/fleet/kanban.db"
    make_board(root, "other")
    monkeypatch.setenv("HERMES_KANBAN_BOARD", "Other")
    assert kanban.board_db() == root / "kanban/boards/other/kanban.db"
    monkeypatch.setenv("HERMES_KANBAN_DB", "/pinned.db")
    assert kanban.board_db() == Path("/pinned.db")
    assert kanban.board_db("fleet") == root / "kanban/boards/fleet/kanban.db"
    monkeypatch.setenv("HERMES_KANBAN_TASK", "t_1")
    assert kanban.board_db("fleet") == Path("/pinned.db")


def test_archived_or_missing_env_board_falls_through(
    clean_env: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    make_board(clean_env, "old", archived=True)
    monkeypatch.setenv("HERMES_KANBAN_BOARD", "old")
    assert kanban.board_db() == clean_env / "kanban.db"
    monkeypatch.setenv("HERMES_KANBAN_BOARD", "ghost")
    assert kanban.board_db() == clean_env / "kanban.db"


def test_invalid_explicit_slug(clean_env: Path) -> None:
    with pytest.raises(KanbanError):
        kanban.board_db("../etc")


def test_reads_are_typed_and_read_only(clean_env: Path) -> None:
    db = clean_env / "kanban.db"
    conn = sqlite3.connect(db)
    conn.executescript(SCHEMA)
    conn.execute(
        "INSERT INTO tasks (id, title, status, assignee, priority, created_at) "
        "VALUES ('t_a', 'A', 'done', 'worker', 2, 1764500000), "
        "('t_b', 'B', 'ready', 'reviewer', 0, 1764500100)"
    )
    conn.execute("INSERT INTO task_links VALUES ('t_a', 't_b')")
    conn.execute(
        "INSERT INTO task_comments (task_id, author, body, created_at) "
        "VALUES ('t_b', 'worker', 'hi', 1764500200)"
    )
    conn.commit()
    conn.close()
    board = kanban.Board()
    assert [t.id for t in board.tasks()] == ["t_b", "t_a"]
    assert [t.id for t in board.tasks(status="done")] == ["t_a"]
    a = board.task("t_a")
    assert a.priority == 2 and a.created_at.tzinfo is not None and a.completed_at is None
    assert board.parents("t_b") == ["t_a"] and board.children("t_a") == ["t_b"]
    assert [c.body for c in board.comments("t_b")] == ["hi"]
    with pytest.raises(KanbanError, match="no task"):
        board.task("t_zz")
    with board._connect() as ro, pytest.raises(sqlite3.OperationalError, match="readonly"):
        ro.execute("DELETE FROM tasks")


def test_missing_board_is_a_kanban_error(clean_env: Path) -> None:
    with pytest.raises(KanbanError, match="no kanban database"):
        kanban.Board()


def test_worker_env_helpers(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("HERMES_KANBAN_WORKSPACE", raising=False)
    monkeypatch.delenv("HERMES_KANBAN_TASK", raising=False)
    assert kanban.current_workspace() is None and kanban.current_task_id() is None
    monkeypatch.setenv("HERMES_KANBAN_WORKSPACE", "/w")
    assert kanban.current_workspace() == Path("/w")
