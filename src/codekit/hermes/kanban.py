"""Read-only access to the Hermes kanban board (SQLite).

``board_db`` mirrors ``hermes_cli.kanban_db.kanban_db_path`` (Hermes 2df06246e1). A
contract test compares the two over a matrix of environments, so drift fails CI.

1. A worker or delegated child (``HERMES_KANBAN_TASK`` or
   ``HERMES_DELEGATED_CHILD_CONTEXT`` set) with ``HERMES_KANBAN_DB`` pinned always gets
   the pin, even for an explicit board: the pin is the worker's board fence.
2. Otherwise an explicit ``board`` wins, then ``HERMES_KANBAN_DB``.
3. Then ``HERMES_KANBAN_BOARD`` (only when that board has a ``board.json`` that is not
   archived), then ``<root>/kanban/current`` (only when that board has a ``board.json``).
4. Then ``default``, whose database is ``<root>/kanban.db``.

The root is ``HERMES_KANBAN_HOME``, else the Hermes root that ``HERMES_HOME`` belongs to.
The database is opened with ``mode=ro``: these helpers never create or write a board.
"""

from __future__ import annotations

import datetime as _dt
import heapq
import json
import os
import re
import sqlite3
import urllib.parse
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, fields
from decimal import Decimal
from pathlib import Path
from typing import ClassVar

from codekit.errors import KanbanError

_SLUG = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}")
DEFAULT_BOARD = "default"
_EPOCH = _dt.datetime(1970, 1, 1, tzinfo=_dt.UTC)
_MICROSECOND = _dt.timedelta(microseconds=1)


def _expand(raw: str) -> Path:
    return Path(raw).expanduser()


def hermes_root() -> Path:
    """The Hermes root that holds the shared kanban (Linux and macOS layout)."""
    override = os.environ.get("HERMES_KANBAN_HOME", "").strip()
    if override:
        return _expand(override)
    native = Path.home() / ".hermes"
    raw = os.environ.get("HERMES_HOME", "").strip()
    if not raw:
        return native
    env_path = _expand(raw)
    try:
        env_path.resolve().relative_to(native.resolve())
    except ValueError:
        return env_path.parent.parent if env_path.parent.name == "profiles" else env_path
    return native


def normalize_slug(slug: str) -> str | None:
    """Lowercase and strip a board slug; ``None`` when empty; ``KanbanError`` when invalid."""
    s = slug.strip().lower()
    if not s:
        return None
    if not _SLUG.fullmatch(s):
        raise KanbanError(f"invalid board slug {slug!r}")
    return s


def _live_board(root: Path, candidate: str, *, skip_archived: bool) -> str | None:
    try:
        slug = normalize_slug(candidate)
    except KanbanError:
        return None
    if slug is None:
        return None
    if slug == DEFAULT_BOARD:
        return slug
    meta = root / "kanban" / "boards" / slug / "board.json"
    if not meta.exists():
        return None
    if not skip_archived:
        return slug
    try:
        data = json.loads(meta.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    if isinstance(data, dict) and data.get("archived"):
        return None
    return slug


def _fenced() -> bool:
    if os.environ.get("HERMES_DELEGATED_CHILD_CONTEXT"):
        return True
    return bool(os.environ.get("HERMES_KANBAN_TASK", "").strip())


def board_db(board: str | None = None) -> Path:
    """Path of the SQLite file for ``board`` (see the module docstring for the order)."""
    root = hermes_root()
    pin = os.environ.get("HERMES_KANBAN_DB", "").strip()
    slug = normalize_slug(board) if board is not None else None
    if pin and (slug is None or _fenced()):
        return _expand(pin)
    if slug is None:
        slug = _live_board(root, os.environ.get("HERMES_KANBAN_BOARD", ""), skip_archived=True)
    if slug is None:
        current = root / "kanban" / "current"
        try:
            if current.exists():
                text = current.read_text(encoding="utf-8-sig")
                slug = _live_board(root, text, skip_archived=False)
        except OSError:
            slug = None
    if slug is None or slug == DEFAULT_BOARD:
        return root / "kanban.db"
    return root / "kanban" / "boards" / slug / "kanban.db"


def _timestamp(row: sqlite3.Row, column: str, *, kind: str) -> _dt.datetime:
    """Read a required SQLite value as a UTC datetime without changing the row.

    Integers and reals are epoch seconds. Read text with ``datetime.fromisoformat``.
    Treat naive text as UTC and convert offset text to UTC. Reject other storage
    types and values outside the datetime range with the original value and row ID.
    """
    value = row[column]
    try:
        if isinstance(value, int | float):
            return _dt.datetime.fromtimestamp(value, tz=_dt.UTC)
        if isinstance(value, str):
            stamp = _dt.datetime.fromisoformat(value)
            if stamp.tzinfo is None:
                return stamp.replace(tzinfo=_dt.UTC)
            return stamp.astimezone(_dt.UTC)
        raise ValueError("expected epoch seconds or ISO format text")
    except (ValueError, OverflowError, OSError) as exc:
        raise KanbanError(
            f"invalid timestamp for {kind} {row['id']!r}, column {column}: {value!r}"
        ) from exc


def _optional_task_timestamp(row: sqlite3.Row, column: str) -> _dt.datetime | None:
    return None if row[column] is None else _timestamp(row, column, kind="task")


def _created_seconds(row: sqlite3.Row, *, kind: str) -> Decimal:
    stamp = _timestamp(row, "created_at", kind=kind)
    value = row["created_at"]
    # Keep sub-microsecond ordering for epoch reals without converting ISO times
    # through a binary float. Use the epoch real's round-trip decimal spelling.
    if isinstance(value, int | float):
        return Decimal(str(value))
    return Decimal(f"{(stamp - _EPOCH) // _MICROSECOND}e-6")


@dataclass(frozen=True, slots=True)
class _RowFields:
    # Prevent Python's sequence iteration fallback through __getitem__.
    __iter__: ClassVar[None] = None

    def __getitem__(self, name: str) -> object:
        if any(field.name == name for field in fields(self)):
            return getattr(self, name)
        raise KeyError(name)

    def get(self, name: str, default: object = None) -> object:
        """Return a declared field's value, or ``default`` if the name is unknown."""
        try:
            return self[name]
        except KeyError:
            return default


@dataclass(frozen=True, slots=True)
class Task(_RowFields):
    """A task row.

    ``row.id`` reads its ID as an attribute.
    ``row["id"]`` reads its ID by field name.
    """

    id: str
    title: str
    status: str
    assignee: str | None
    priority: int
    created_at: _dt.datetime
    started_at: _dt.datetime | None
    completed_at: _dt.datetime | None
    body: str | None
    result: str | None
    branch_name: str | None
    workspace_path: str | None
    session_id: str | None


@dataclass(frozen=True, slots=True)
class Comment(_RowFields):
    """A comment row.

    ``row.id`` reads its ID as an attribute.
    ``row["id"]`` reads its ID by field name.
    """

    id: int
    task_id: str
    author: str
    body: str
    created_at: _dt.datetime


_TASK_COLUMNS = (
    "id, title, status, assignee, priority, created_at, started_at, completed_at, "
    "body, result, branch_name, workspace_path, session_id"
)
_TASK_BY_ID = f"SELECT {_TASK_COLUMNS} FROM tasks WHERE id = ?"


def _task(row: sqlite3.Row) -> Task:
    return Task(
        id=row["id"],
        title=row["title"],
        status=row["status"],
        assignee=row["assignee"],
        priority=int(row["priority"] or 0),
        created_at=_timestamp(row, "created_at", kind="task"),
        started_at=_optional_task_timestamp(row, "started_at"),
        completed_at=_optional_task_timestamp(row, "completed_at"),
        body=row["body"],
        result=row["result"],
        branch_name=row["branch_name"],
        workspace_path=row["workspace_path"],
        session_id=row["session_id"],
    )


class Board:
    """A read-only view of one board."""

    def __init__(self, board: str | None = None, *, path: str | os.PathLike[str] | None = None):
        self.path = Path(path) if path is not None else board_db(board)
        if not self.path.is_file() or self.path.stat().st_size == 0:
            raise KanbanError(f"no kanban database at {self.path}")

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        uri = f"file:{urllib.parse.quote(os.fspath(self.path))}?mode=ro"
        try:
            conn = sqlite3.connect(uri, uri=True, timeout=5)
        except sqlite3.Error as exc:
            raise KanbanError(f"cannot open {self.path}: {exc}") from exc
        conn.row_factory = sqlite3.Row
        try:
            yield conn
        except sqlite3.Error as exc:
            raise KanbanError(f"{self.path}: {exc}") from exc
        finally:
            conn.close()

    def tasks(
        self,
        *,
        status: str | None = None,
        assignee: str | None = None,
        limit: int = 200,
    ) -> list[Task]:
        """Tasks by creation time (newest first), then ID. Filter before limiting."""
        take = int(limit)
        if take == 0:
            return []
        where, args = [], []
        if status is not None:
            where.append("status = ?")
            args.append(status)
        if assignee is not None:
            where.append("assignee = ?")
            args.append(assignee)
        sql = "SELECT id, created_at FROM tasks"
        if where:
            sql += " WHERE " + " AND ".join(where)

        def order(row: sqlite3.Row) -> tuple[Decimal, str]:
            task_id: str = row["id"]
            return _created_seconds(row, kind="task").copy_negate(), task_id

        with self._connect() as conn:
            # Rank only IDs and timestamps before loading payloads. Keep both
            # reads on the same snapshot even if a writer updates the board.
            conn.execute("BEGIN")
            candidates = conn.execute(sql, args)
            selected = (
                sorted(candidates, key=order)
                if take < 0
                else heapq.nsmallest(take, candidates, key=order)
            )
            return [_task(conn.execute(_TASK_BY_ID, (r["id"],)).fetchone()) for r in selected]

    def task(self, task_id: str) -> Task:
        with self._connect() as conn:
            row = conn.execute(_TASK_BY_ID, (task_id,)).fetchone()
        if row is None:
            raise KanbanError(f"no task {task_id!r} in {self.path}")
        return _task(row)

    def comments(self, task_id: str) -> list[Comment]:
        """Comments on one task by creation time (oldest first), then ID."""
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT id, task_id, author, body, created_at FROM task_comments WHERE task_id = ?",
                (task_id,),
            ).fetchall()
        rows.sort(key=lambda r: (_created_seconds(r, kind="comment"), r["id"]))
        out = []
        for r in rows:
            created = _timestamp(r, "created_at", kind="comment")
            out.append(Comment(int(r["id"]), r["task_id"], r["author"], r["body"], created))
        return out

    def parents(self, task_id: str) -> list[str]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT parent_id FROM task_links WHERE child_id = ? ORDER BY parent_id",
                (task_id,),
            ).fetchall()
        return [r[0] for r in rows]

    def children(self, task_id: str) -> list[str]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT child_id FROM task_links WHERE parent_id = ? ORDER BY child_id",
                (task_id,),
            ).fetchall()
        return [r[0] for r in rows]


def current_task_id() -> str | None:
    """The kanban task this worker runs for (``HERMES_KANBAN_TASK``), or ``None``."""
    return os.environ.get("HERMES_KANBAN_TASK") or None


def current_workspace() -> Path | None:
    """The task workspace (``HERMES_KANBAN_WORKSPACE``), or ``None`` outside a worker.

    The mined corpus has 40 ``KeyError: 'HERMES_KANBAN_WORKSPACE'`` failures from
    ``os.environ[...]`` in sessions that were not kanban workers.
    """
    raw = os.environ.get("HERMES_KANBAN_WORKSPACE")
    return Path(raw) if raw else None
