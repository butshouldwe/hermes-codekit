import json
import sqlite3
from collections.abc import Iterator, Mapping
from contextlib import closing, contextmanager
from dataclasses import FrozenInstanceError, fields
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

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
_INSERT_SAMPLE_TASK = (
    "INSERT INTO tasks (id, title, status, created_at) VALUES ('a', 'A', 'ready', 0)"
)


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


@pytest.fixture
def board_path(tmp_path: Path) -> Path:
    path = tmp_path / "board.db"
    with closing(sqlite3.connect(path)) as conn:
        # Allow a damaged required timestamp, but keep the normal SQLite affinities.
        conn.executescript(SCHEMA.replace("created_at INTEGER NOT NULL", "created_at INTEGER"))
    return path


@pytest.fixture(params=["task", "comment"])
def row(board_path: Path, request: pytest.FixtureRequest) -> kanban.Task | kanban.Comment:
    with closing(sqlite3.connect(board_path)) as conn, conn:
        conn.execute(_INSERT_SAMPLE_TASK)
        conn.execute("INSERT INTO task_comments VALUES (1, 'a', 'reader', 'note', 0)")
    board = kanban.Board(path=board_path)
    return board.task("a") if request.param == "task" else board.comments("a")[0]


def test_row_brackets_expose_only_declared_fields(row: kanban.Task | kanban.Comment) -> None:
    for field in fields(row):
        assert row[field.name] == getattr(row, field.name)
    for name in ("missing", "__class__", "get", "__dataclass_fields__"):
        with pytest.raises(KeyError) as exc:
            row[name]
        assert exc.value.args == (name,)


def test_row_get_keeps_present_values_and_defaults_for_missing_names(
    row: kanban.Task | kanban.Comment,
) -> None:
    default = object()
    for field in fields(row):
        assert row.get(field.name, default) == getattr(row, field.name)
    assert row.get("missing") is None
    assert row.get("get", default=default) is default


def test_row_retains_dataclass_semantics(row: kanban.Task | kanban.Comment) -> None:
    twin = type(row)(**{field.name: getattr(row, field.name) for field in fields(row)})
    assert row == twin and hash(row) == hash(twin)
    assert not hasattr(row, "__dict__") and not hasattr(row, "keys")
    assert not isinstance(row, Mapping)
    with pytest.raises(FrozenInstanceError):
        setattr(row, fields(row)[0].name, "other")
    with pytest.raises(TypeError):
        iter(cast(Any, row))


@pytest.fixture(params=["created_at", "started_at", "completed_at", "comment"])
def timestamp_column(request: pytest.FixtureRequest) -> str:
    column: str = request.param
    return column


def _row_with_timestamp(
    path: Path, column: str, value: object
) -> tuple[kanban.Board, str | int, str]:
    with closing(sqlite3.connect(path)) as conn, conn:
        if column == "comment":
            conn.execute(
                "INSERT INTO task_comments VALUES (17, 'a', 'reader', 'note', ?)", (value,)
            )
            return kanban.Board(path=path), 17, "created_at"
        conn.execute(_INSERT_SAMPLE_TASK)
        conn.execute(f"UPDATE tasks SET {column} = ? WHERE id = 'a'", (value,))
        return kanban.Board(path=path), "a", column


@pytest.mark.parametrize(
    "value",
    [
        "2000-01-02T03:04:05.123456+00:00",
        "2000-01-02T08:34:05.123456+05:30",
        "2000-01-02T03:04:05.123456",
    ],
    ids=["utc", "offset", "naive"],
)
def test_text_timestamp_normalizes_to_utc(
    board_path: Path, timestamp_column: str, value: str
) -> None:
    board, _, column = _row_with_timestamp(board_path, timestamp_column, value)
    row = board.comments("a")[0] if timestamp_column == "comment" else board.task("a")
    timestamp = getattr(row, column)
    assert timestamp == datetime(2000, 1, 2, 3, 4, 5, 123456, tzinfo=UTC)
    assert timestamp.tzinfo is UTC


@pytest.mark.parametrize(
    "value",
    ["", "yesterday", float("inf"), 10**18, b"2000-01-02", "0001-01-01T00:00:00+01:00"],
    ids=["empty", "invalid-text", "infinity", "huge-epoch", "blob", "utc-underflow"],
)
def test_invalid_timestamp_names_row_column_and_value(
    board_path: Path, timestamp_column: str, value: object
) -> None:
    _assert_bad_timestamp(board_path, timestamp_column, value)


@pytest.mark.parametrize("column", ["created_at", "comment"])
def test_null_required_timestamp_names_row_column_and_value(board_path: Path, column: str) -> None:
    _assert_bad_timestamp(board_path, column, None)


def _assert_bad_timestamp(path: Path, target: str, value: object) -> None:
    board, row_id, column = _row_with_timestamp(path, target, value)
    with pytest.raises(KanbanError) as err:
        if target == "comment":
            board.comments("a")
        else:
            board.task("a")
    kind = "comment" if target == "comment" else "task"
    message = str(err.value)
    assert f"{kind} {row_id!r}" in message
    assert column in message
    assert repr(value) in message


@pytest.fixture
def mixed_board(board_path: Path) -> kanban.Board:
    stamps = [
        ("old", 0),
        ("utc", "1970-01-01T00:00:01+00:00"),
        ("new", 4),
        ("offset", "1970-01-01T01:00:02.5+01:00"),
        ("float", 2.5),
        ("naive", "1970-01-01T00:00:03"),
    ]
    with closing(sqlite3.connect(board_path)) as conn, conn:
        conn.executemany(
            "INSERT INTO tasks (id, title, status, created_at) VALUES (?, 'Example', 'ready', ?)",
            stamps,
        )
        conn.executemany(
            "INSERT INTO task_comments (task_id, author, body, created_at) "
            "VALUES ('thread', 'reader', ?, ?)",
            stamps,
        )
    return kanban.Board(path=board_path)


def test_tasks_order_mixed_storage_by_time_then_id(mixed_board: kanban.Board) -> None:
    want = ["new", "naive", "float", "offset", "utc", "old"]
    assert [task.id for task in mixed_board.tasks()] == want


def test_tasks_limit_applies_after_mixed_storage_order(mixed_board: kanban.Board) -> None:
    assert [task.id for task in mixed_board.tasks(limit=1)] == ["new"]


def test_comments_order_mixed_storage_by_time_then_id(mixed_board: kanban.Board) -> None:
    assert [comment.body for comment in mixed_board.comments("thread")] == [
        "old",
        "utc",
        "offset",
        "float",
        "naive",
        "new",
    ]


def test_tasks_limit_does_not_decode_dropped_body(mixed_board: kanban.Board) -> None:
    with closing(sqlite3.connect(mixed_board.path)) as conn, conn:
        conn.execute("UPDATE tasks SET body = CAST(x'FF' AS TEXT) WHERE id = 'old'")
        conn.execute("UPDATE tasks SET body = 'winner' WHERE id = 'new'")
    with pytest.raises(KanbanError, match="Could not decode to UTF-8"):
        mixed_board.task("old")
    assert [(task.id, task.body) for task in mixed_board.tasks(limit=1)] == [("new", "winner")]


def test_limited_tasks_use_one_snapshot(board_path: Path) -> None:
    with closing(sqlite3.connect(board_path)) as writer:
        writer.execute("PRAGMA journal_mode = WAL")
        writer.execute(_INSERT_SAMPLE_TASK)
        writer.execute("UPDATE tasks SET body = 'before' WHERE id = 'a'")
        writer.commit()
        changed = False

        class ConcurrentBoard(kanban.Board):
            @contextmanager
            def _connect(self) -> Iterator[sqlite3.Connection]:
                def notify(cursor: sqlite3.Cursor, values: tuple[object, ...]) -> sqlite3.Row:
                    nonlocal changed
                    if not changed:
                        # A real write after SQLite has read the first result row.
                        writer.execute("UPDATE tasks SET body = 'after' WHERE id = 'a'")
                        writer.commit()
                        changed = True
                    return sqlite3.Row(cursor, values)

                with super()._connect() as reader:
                    reader.row_factory = notify
                    yield reader

        tasks = ConcurrentBoard(path=board_path).tasks(limit=1)
        assert changed
        assert [(task.id, task.body) for task in tasks] == [("a", "before")]
        assert kanban.Board(path=board_path).task("a").body == "after"


def test_epoch_board_preserves_filters_default_limit_and_numeric_order(board_path: Path) -> None:
    with closing(sqlite3.connect(board_path)) as conn, conn:
        conn.executemany(
            "INSERT INTO tasks (id, title, status, assignee, created_at) "
            "VALUES (?, 'Example', 'ready', 'reader', ?)",
            [(f"row-{i:03d}", i) for i in range(202)],
        )
        conn.executemany(
            "INSERT INTO tasks (id, title, status, assignee, created_at) "
            "VALUES (?, 'Example', ?, ?, 300)",
            [("exclude-status", "done", "reader"), ("exclude-assignee", "ready", "other")],
        )
        conn.executemany(
            "INSERT INTO tasks (id, title, status, created_at) VALUES (?, 'Close', 'done', ?)",
            [("earlier", 400.0000001), ("later", 400.0000002)],
        )
    board = kanban.Board(path=board_path)
    assert [t.id for t in board.tasks(status="ready", assignee="reader")] == [
        f"row-{i:03d}" for i in range(201, 1, -1)
    ]
    assert [t.id for t in board.tasks(limit=2)] == ["later", "earlier"]
    assert board.tasks(limit=0) == []
    assert len(board.tasks(limit=-1)) == 206
