"""Order the instants used to construct the rows, not their stored encodings."""

import os
import random
import sqlite3
import sys
from collections import Counter
from contextlib import closing
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory

from codekit.hermes.kanban import Board

EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
FORMS = ("integer", "real", "utc", "offset", "naive", "week")
SCHEMA = """
CREATE TABLE tasks (id TEXT PRIMARY KEY, title TEXT, status TEXT, assignee TEXT, priority INTEGER,
  created_at INTEGER, started_at INTEGER, completed_at INTEGER, body TEXT, result TEXT,
  branch_name TEXT, workspace_path TEXT, session_id TEXT);
CREATE TABLE task_comments (id INTEGER PRIMARY KEY, task_id TEXT, author TEXT, body TEXT,
  created_at INTEGER);
CREATE INDEX comment_threads ON task_comments (task_id, created_at DESC, id DESC);
"""


def _encode(micros: int, form: str, rng: random.Random) -> int | float | str:
    if form == "integer":
        assert micros % 1_000_000 == 0
        return micros // 1_000_000
    if form == "real":
        return micros / 1_000_000
    instant = EPOCH + timedelta(microseconds=micros)
    if form == "utc":
        return instant.isoformat().replace("+00:00", rng.choice(["Z", "+00:00"]))
    if form == "offset":
        minutes = rng.choice((-725, -60, 150, 330, 840))
        return instant.astimezone(timezone(timedelta(minutes=minutes))).isoformat()
    if form == "naive":
        return instant.replace(tzinfo=None).isoformat(sep=rng.choice(["T", " ", "🌍"]))
    assert form == "week"
    year, week, day = instant.isocalendar()
    return f"{year:04d}-W{week:02d}-{day}T{instant.time().isoformat()}Z"


def _verdict(line: str) -> None:
    if path := os.environ.get("CODEKIT_KANBAN_PROP_VERDICT"):
        with Path(path).open("x", encoding="utf-8") as stream:
            stream.write(line + "\n")


def test_mixed_storage_order_matches_instants() -> None:
    seed_text = os.environ.get("CODEKIT_KANBAN_PROP_SEED")
    seed = int(seed_text) if seed_text is not None else random.SystemRandom().getrandbits(64)
    count = int(os.environ.get("CODEKIT_KANBAN_PROP_CASES", "75"))
    print(f"CODEKIT_KANBAN_PROP_SEED={seed} CODEKIT_KANBAN_PROP_CASES={count}", file=sys.stderr)
    assert count >= 30
    rng = random.Random(seed)
    coverage: Counter[str] = Counter()
    with TemporaryDirectory() as directory:
        path = Path(directory) / "example.db"
        with closing(sqlite3.connect(path)) as conn:
            conn.execute("PRAGMA synchronous = OFF")  # Ephemeral fixture, no crash recovery needed.
            conn.executescript(SCHEMA)
            board = Board(path=path)
            for case in range(count):
                base = rng.randint(-200_000_000, 200_000_000) * 1_000_000
                # Force mixed-form ties and close instants, plus a random order and range.
                pairs = [(base, "integer"), (base + 125001, "real"), (base + 125001, "offset")]
                for form in ("utc", "offset", "naive", "week"):
                    pairs.append((base + rng.randint(-10_000_000, 10_000_000), form))
                pairs.extend((base + i, "real") for i in (100001, 100002))
                rng.shuffle(pairs)
                rows = [
                    (i, micros, form, _encode(micros, form, rng))
                    for i, (micros, form) in enumerate(pairs, 1)
                ]
                coverage.update(form for _, _, form, _ in rows)
                with conn:
                    conn.execute("DELETE FROM tasks")
                    conn.execute("DELETE FROM task_comments")
                    conn.executemany(
                        "INSERT INTO tasks (id, title, status, created_at) "
                        "VALUES (?, 'A', 'ready', ?)",
                        [(f"t{i}", stamp) for i, _, _, stamp in reversed(rows)],
                    )
                    conn.executemany(
                        "INSERT INTO task_comments VALUES (?, 'thread', 'reader', 'note', ?)",
                        [(i, stamp) for i, _, _, stamp in reversed(rows)],
                    )
                newest = [f"t{i}" for i, _, _, _ in sorted(rows, key=lambda row: (-row[1], row[0]))]
                oldest = [i for i, _, _, _ in sorted(rows, key=lambda row: (row[1], row[0]))]
                limit = rng.randrange(1, len(rows))
                got = (
                    [t.id for t in board.tasks()],
                    [t.id for t in board.tasks(limit=limit)],
                    [c.id for c in board.comments("thread")],
                )
                expected = (newest, newest[:limit], oldest)
                if got != expected:
                    _verdict(f"fail case {case} seed {seed}")
                assert got == expected, (case, limit, rows)
    assert all(coverage[form] >= count for form in FORMS)
    _verdict(f"pass {count}")


if __name__ == "__main__":
    test_mixed_storage_order_matches_instants()
