"""codekit.survey against synthetic Hermes state.db files: counts, window, privacy, read-only."""

from __future__ import annotations

import datetime as dt
import json
import os
import sqlite3
import subprocess
import sys
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

from codekit import __version__, survey

# The subset of Hermes's sessions and messages tables the survey reads, with the column
# types and constraints Hermes declares (persistence/sqlite/_schema_ddl.py).
SCHEMA = """
create table sessions (
    id text primary key,
    source text not null,
    user_id text,
    cwd text,
    profile_name text,
    started_at real not null,
    ended_at real
);
create table messages (
    id integer primary key autoincrement,
    session_id text not null references sessions(id),
    role text not null,
    content text,
    tool_call_id text,
    tool_calls text,
    tool_name text,
    timestamp real not null,
    active integer not null default 1
);
"""

UNTIL = "2026-11-30T00:00:00Z"
END = dt.datetime(2026, 11, 30, tzinfo=dt.UTC).timestamp()
START = END - 30 * 86400
DAY = 86400.0

# Private-looking strings a cell can hold. None may reach the output.
SECRET = "private-marker-token-7f3a9c"  # stands in for a credential; not key-shaped
PRIVATE_PATH = "/home/alice-private/acme-roadmap/notes.md"
PRIVATE_MODULE = "acme_internal_widgets"
HOSTNAME = "alice-laptop.corp.example"
SESSION_ID = "20261120_alice_7f3a9c"
PROFILE = "secretprofile-alice"
CUSTOM_EXCEPTION = "AcmeWidgetQuotaError"


class Db:
    """A state.db written the way Hermes stores execute_code calls and results."""

    def __init__(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self.con = sqlite3.connect(path)
        self.con.executescript(SCHEMA)
        self.calls = 0
        self.closed = False

    def session(self, sid: str, started: float = START + DAY) -> str:
        self.con.execute(
            "insert into sessions (id, source, user_id, cwd, profile_name, started_at) "
            "values (?, 'cli', 'alice', ?, ?, ?)",
            (sid, PRIVATE_PATH, PROFILE, started),
        )
        return sid

    def cell(
        self,
        sid: str,
        code: str,
        status: str | None = "success",
        ts: float = START + 2 * DAY,
        output: str = "",
        error: str | None = None,
        result_ts: float | None = None,
    ) -> str:
        self.calls += 1
        call_id = f"call_{sid}_{self.calls}"
        call = {
            "id": call_id,
            "call_id": call_id,
            "type": "function",
            "function": {"name": "execute_code", "arguments": json.dumps({"code": code})},
        }
        self.con.execute(
            "insert into messages (session_id, role, content, tool_calls, timestamp) "
            "values (?, 'assistant', '', ?, ?)",
            (sid, json.dumps([call]), ts),
        )
        if status is not None:
            body: dict[str, Any] = {"status": status, "output": output}
            if error is not None:
                body["error"] = error
            self.con.execute(
                "insert into messages (session_id, role, content, tool_call_id, tool_name, "
                "timestamp) values (?, 'tool', ?, ?, 'execute_code', ?)",
                (sid, json.dumps(body), call_id, ts + 1 if result_ts is None else result_ts),
            )
        return call_id

    def close(self) -> None:
        if self.closed:
            return
        self.closed = True
        self.con.commit()
        self.con.close()


@pytest.fixture
def home(tmp_path: Path) -> Path:
    # A space and a '#' in the path: a raw file: URI would cut it off at the '#'.
    return tmp_path / "hermes home #1"


@pytest.fixture
def make_db(home: Path) -> Iterator[Callable[[str | None], Db]]:
    opened: list[Db] = []

    def make(profile: str | None = None) -> Db:
        base = home if profile is None else home / "profiles" / profile
        db = Db(base / "state.db")
        opened.append(db)
        return db

    yield make
    for db in opened:
        db.close()


def run(
    capsys: pytest.CaptureFixture[str], home: Path, *extra: str
) -> tuple[int, str, dict[str, Any] | None]:
    """Run the survey on ``home``; return (exit code, printed text, JSON or None)."""
    out = home.parent / "survey.json"
    out.unlink(missing_ok=True)
    code = survey.main(["--home", str(home), "--until", UNTIL, "--json", str(out), *extra])
    text = capsys.readouterr().out
    data = json.loads(out.read_text()) if out.exists() else None
    return code, text, data


def family(data: dict[str, Any], name: str) -> dict[str, Any]:
    rows = [r for r in data["families"] if r["family"] == name]
    assert len(rows) == 1
    row: dict[str, Any] = rows[0]
    return row


def exceptions(data: dict[str, Any]) -> dict[str, int]:
    return {r["name"]: r["failures"] for r in data["exceptions"]}


def test_two_profiles_add_up(
    capsys: pytest.CaptureFixture[str], home: Path, make_db: Callable[[str | None], Db]
) -> None:
    for profile in (None, "work"):
        db = make_db(profile)
        sid = db.session(f"s-{profile}")
        db.cell(sid, "import json\njson.loads('{}')")
        db.cell(sid, "import json\njson.loads('{')", "error", error="JSONDecodeError: x")
        db.close()
    code, text, data = run(capsys, home)
    assert code == 0 and data is not None
    assert (data["cells"], data["failures"], data["sessions"]) == (4, 2, 2)
    assert data["failure_rate"] == 0.5
    row = family(data, "json parse")
    assert (row["cells"], row["failures"], row["sessions"], row["score"]) == (4, 2, 2, 4)
    assert (row["preventable_failures"], row["preventable_sessions"]) == (2, 2)
    assert row["top_exceptions"] == [["JSONDecodeError", 2]]
    assert data["schema_version"] == survey.SCHEMA_VERSION
    assert data["codekit_version"] == __version__
    assert "cells 4  failures 2 (50.0%)  sessions 2" in text.splitlines()[0]
    assert text.rstrip().endswith(survey.ISSUE_URL)


def test_output_holds_no_private_strings(
    capsys: pytest.CaptureFixture[str],
    home: Path,
    make_db: Callable[[str | None], Db],
) -> None:
    db = make_db(PROFILE)
    sid = db.session(SESSION_ID)
    leaky = (
        f"import {PRIVATE_MODULE}\nkey = {SECRET!r}\nopen({PRIVATE_PATH!r}).read()\n"
        f"print({HOSTNAME!r})\nsubprocess.run([{PRIVATE_PATH!r}, {SECRET!r}])\n"
    )
    output = f"{SECRET}\n{PRIVATE_PATH}\n{HOSTNAME}\n"
    db.cell(
        sid,
        leaky,
        "error",
        output=output,
        error=(
            f'Traceback:\n  File "{PRIVATE_PATH}"\n'
            f"ModuleNotFoundError: No module named '{PRIVATE_MODULE}.sub'"
        ),
    )
    db.cell(sid, leaky, "error", output=output, error=f"{CUSTOM_EXCEPTION}: {SECRET}")
    db.cell(sid, leaky, "success", output=output)
    db.cell(sid, leaky, "error", output=output, error=f"NameError: {SECRET}")
    db.close()
    code, text, data = run(capsys, home)
    assert code == 0 and data is not None
    assert data["cells"] == 4 and data["failures"] == 3
    # The new figures are present and are counts, not names.
    assert data["guard_bypass"] == {"cells": 4, "sessions": 1, "failures": 3}
    assert data["agent_code_errors"] == sorted(survey.AGENT_CODE_ERRORS)
    row = family(data, "file read")
    assert (row["preventable_failures"], row["bypass_cells"]) == (2, 4)
    assert (row["mean_retries"], row["unrecovered_failures"]) == (1.5, 1)
    for row in data["families"]:
        for key, value in row.items():
            if key not in {"family", "top_exceptions"}:
                assert value is None or isinstance(value, int | float), (key, value)
    assert all(isinstance(v, int) for v in data["guard_bypass"].values())
    dumped = json.dumps(data)
    forbidden = [SECRET, PRIVATE_PATH, PRIVATE_MODULE, HOSTNAME, SESSION_ID, PROFILE]
    forbidden += [CUSTOM_EXCEPTION, "alice", str(home), home.name]
    for value in forbidden:
        assert value not in text, value
        assert value not in dumped, value


def test_only_allowed_exception_names_are_shown(
    capsys: pytest.CaptureFixture[str], home: Path, make_db: Callable[[str | None], Db]
) -> None:
    db = make_db(None)
    sid = db.session("s1")
    errors = [
        f"{CUSTOM_EXCEPTION}: quota",  # a private class
        "acme.widgets.SecretSauceException: x",  # dotted, private
        "ValueError: bad",  # built-in
        "json.decoder.JSONDecodeError: Expecting value",  # stdlib allowlist
        "subprocess.CalledProcessError: Command returned 1",
        "codekit.errors.ToolError: terminal: denied",  # codekit's own
    ]
    for error in errors:
        db.cell(sid, "x = 1", "error", error=error)
    db.cell(sid, "x = 1", "timeout", error="cell timed out")
    db.cell(sid, "x = 1", "error", error="no class named here")
    db.close()
    _, text, data = run(capsys, home)
    assert data is not None
    assert exceptions(data) == {
        "(other)": 2,
        "ValueError": 1,
        "JSONDecodeError": 1,
        "CalledProcessError": 1,
        "ToolError": 1,
        "(timeout)": 1,
        "(none)": 1,
    }
    assert CUSTOM_EXCEPTION not in text and "SecretSauce" not in text


def test_exception_allowlist() -> None:
    assert survey.exception_label("KeyError") == "KeyError"
    assert survey.exception_label("UnicodeDecodeError") == "UnicodeDecodeError"
    assert survey.exception_label("OperationalError") == "OperationalError"
    assert survey.exception_label("TimeoutExpired") == "TimeoutExpired"
    assert survey.exception_label("JsonError") == "JsonError"
    assert survey.exception_label("YamlSubsetError") == "YamlSubsetError"
    assert survey.exception_label(CUSTOM_EXCEPTION) == "(other)"
    assert survey.exception_label("PrivateFooError") == "(other)"


def test_module_names_need_the_flag(
    capsys: pytest.CaptureFixture[str], home: Path, make_db: Callable[[str | None], Db]
) -> None:
    db = make_db(None)
    sid = db.session("s1")
    db.cell(
        sid,
        f"import {PRIVATE_MODULE}",
        "error",
        error=f"ModuleNotFoundError: No module named '{PRIVATE_MODULE}.deep'",
    )
    db.close()
    _, text, data = run(capsys, home)
    assert data is not None
    assert PRIVATE_MODULE not in text and PRIVATE_MODULE not in json.dumps(data)
    assert data["missing_module_failures"] == 1 and "missing_modules" not in data
    assert "missing-module failures: 1" in text
    _, text, data = run(capsys, home, "--show-modules")
    assert data is not None
    assert data["missing_modules"] == {PRIVATE_MODULE: 1}
    assert f"missing modules (failures): {PRIVATE_MODULE} 1" in text


def test_databases_are_opened_read_only(
    capsys: pytest.CaptureFixture[str],
    home: Path,
    make_db: Callable[[str | None], Db],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    paths = []
    for profile in (None, "p1"):
        db = make_db(profile)
        db.cell(db.session("s"), "import yaml", "error", error="ModuleNotFoundError: x")
        db.close()
        paths.append(home / "state.db" if profile is None else home / "profiles/p1/state.db")
    before = {p: (p.read_bytes(), p.stat().st_mtime_ns) for p in paths}
    listing = sorted(home.rglob("*"))
    seen: list[tuple[str, bool]] = []
    real_connect = sqlite3.connect

    def spy(database: str, *args: Any, **kwargs: Any) -> sqlite3.Connection:
        seen.append((database, kwargs.get("uri", False)))
        con: sqlite3.Connection = real_connect(database, *args, **kwargs)
        return con

    monkeypatch.setattr(sqlite3, "connect", spy)
    code, _, data = run(capsys, home)
    assert code == 0 and data is not None and data["cells"] == 2
    assert len(seen) == 2
    for database, uri in seen:
        assert uri and database.startswith("file:") and database.endswith("?mode=ro")
    assert {p: (p.read_bytes(), p.stat().st_mtime_ns) for p in paths} == before
    assert sorted(home.rglob("*")) == listing  # no journal, WAL or other new file


def test_read_only_open_refuses_writes(home: Path, make_db: Callable[[str | None], Db]) -> None:
    make_db(None).close()
    con = survey.connect_read_only(home / "state.db")
    with pytest.raises(sqlite3.OperationalError, match="readonly"):
        con.execute("insert into sessions (id, source, started_at) values ('x', 'cli', 0)")
    con.close()


def test_window_boundaries(
    capsys: pytest.CaptureFixture[str], home: Path, make_db: Callable[[str | None], Db]
) -> None:
    db = make_db(None)
    sid = db.session("s1", started=START - 10 * DAY)
    db.cell(sid, "a = 1", "error", ts=START - 1)  # before the window
    db.cell(sid, "a = 1", "error", ts=START)  # first instant: in
    db.cell(sid, "a = 1", "success", ts=END - 1, result_ts=END + 600)  # result after the end
    db.cell(sid, "a = 1", "error", ts=END)  # the end is exclusive
    late = db.session("s2", started=END + 1)  # starts after the window
    db.cell(late, "a = 1", "error", ts=END + 2)
    db.close()
    _, text, data = run(capsys, home)
    assert data is not None
    assert (data["cells"], data["failures"], data["sessions"]) == (2, 1, 1)
    assert data["window"] == {"start": "2026-10-31T00:00Z", "end": "2026-11-30T00:00Z", "days": 30}
    assert text.startswith("window 2026-10-31T00:00Z .. 2026-11-30T00:00Z (30 days)")
    _, _, data = run(capsys, home, "--days", "31")
    assert data is not None and (data["cells"], data["failures"]) == (3, 2)


def test_failures_need_a_non_success_status(
    capsys: pytest.CaptureFixture[str], home: Path, make_db: Callable[[str | None], Db]
) -> None:
    db = make_db(None)
    sid = db.session("s1")
    db.cell(sid, "a = 1", "success", output="ValueError: printed, not raised")
    db.cell(sid, "a = 1", "error", error="KeyError: 'x'")
    db.cell(sid, "a = 1", "timeout")
    db.cell(sid, "a = 1", "interrupted")
    db.cell(sid, "a = 1", None)  # no result row: unpaired
    db.close()
    _, text, data = run(capsys, home)
    assert data is not None
    assert (data["cells"], data["failures"], data["unpaired_calls"]) == (4, 3, 1)
    assert exceptions(data) == {"KeyError": 1, "(timeout)": 1, "(interrupted)": 1}
    assert "calls without a readable result 1" in text


def test_sessions_are_distinct(
    capsys: pytest.CaptureFixture[str], home: Path, make_db: Callable[[str | None], Db]
) -> None:
    db = make_db(None)
    one = db.session("s1")
    for _ in range(3):
        db.cell(one, "import csv\ncsv.reader([])", "error", error="csv.Error: x")
    two = db.session("s2")
    db.cell(two, "import csv\ncsv.reader([])", "success")
    db.close()
    _, _, data = run(capsys, home, "--days", "7", "--until", "2026-11-08T00:00:00Z")
    assert data is not None
    # run() passes --until too; argparse keeps the last. The cells sit on 2026-11-02.
    row = family(data, "csv")
    # Only s1 had a preventable failure: 3 failures x 1 session.
    assert (row["cells"], row["failures"], row["sessions"], row["score"]) == (4, 3, 2, 3)
    assert row["preventable_sessions"] == 1
    assert row["failures_per_week"] == 3.0
    assert data["sessions"] == 2


def test_rank_and_unclassified(
    capsys: pytest.CaptureFixture[str], home: Path, make_db: Callable[[str | None], Db]
) -> None:
    db = make_db(None)
    for n in range(3):
        sid = db.session(f"s{n}")
        db.cell(sid, "import sqlite3", "error", error="sqlite3.OperationalError: locked")
    db.cell("s0", "import yaml", "error", error="ModuleNotFoundError: No module named 'yaml'")
    db.cell("s0", "x = 1 + 1", "error", error="NameError: y")
    db.cell("s0", "y = 2", "success")
    db.close()
    _, text, data = run(capsys, home)
    assert data is not None
    assert [r["family"] for r in data["families"][:2]] == ["sqlite", "yaml/frontmatter"]
    assert family(data, "sqlite")["score"] == 9
    assert data["unclassified"] == {"cells": 2, "failures": 1}
    assert "unclassified cells 2, failures 1" in text
    lines = text.splitlines()
    table = lines.index(next(line for line in lines if line.startswith("family")))
    assert lines[table + 1].split()[:3] == ["sqlite", "no", "3"]


def test_covered_flags() -> None:
    covered = {f.name for f in survey.FAMILIES if f.covered}
    assert covered == {
        "yaml/frontmatter",
        "text edit+write",
        "shell via terminal()",
        "git",
        "kanban db",
        "json parse",
    }
    assert len({f.name for f in survey.FAMILIES}) == len(survey.FAMILIES)


@pytest.mark.parametrize(
    ("code", "name"),
    [
        ("import yaml\nyaml.safe_load(t)", "yaml/frontmatter"),
        ("parse_frontmatter(t)", "yaml/frontmatter"),
        ("s = t.replace('a', 'b')\np.write_text(s)", "text edit+write"),
        ("replace_once(p, [('a', 'b')])", "text edit+write"),
        ("terminal('ls')", "shell via terminal()"),
        ("run(['git', 'status'])", "git"),
        ("Git(repo).status()", "git"),
        ("sqlite3.connect('kanban.db')", "kanban db"),
        ("json.loads(s)", "json parse"),
        ("loads_json(s)", "json parse"),
        ("urllib.request.urlopen(u)", "http fetch"),
        ("subprocess.run(['ls'])", "subprocess direct"),
        ('run("gh api user")', "github cli (gh)"),
    ],
)
def test_family_patterns(code: str, name: str) -> None:
    assert name in [f.name for f in survey.FAMILIES if f.pattern.search(code)]


def test_covered_flag_in_output(
    capsys: pytest.CaptureFixture[str], home: Path, make_db: Callable[[str | None], Db]
) -> None:
    db = make_db(None)
    db.cell(db.session("s1"), "json.loads(s)\nsqlite3.connect(p)", "error", error="ValueError: x")
    db.close()
    _, text, data = run(capsys, home)
    assert data is not None
    assert family(data, "json parse")["covered"] is True
    assert family(data, "sqlite")["covered"] is False
    flags = {
        line[:20].strip(): line[21:24].strip()
        for line in text.splitlines()
        if line[:20].strip() in {"json parse", "sqlite"}
    }
    assert flags == {"json parse": "yes", "sqlite": "no"}


def test_home_resolution(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    env_home = tmp_path / "from-env"
    flag_home = tmp_path / "from-flag"
    assert survey.resolve_home(None, {"HERMES_HOME": str(env_home)}) == env_home
    assert survey.resolve_home(str(flag_home), {"HERMES_HOME": str(env_home)}) == flag_home
    monkeypatch.setenv("HOME", str(tmp_path / "user"))
    assert survey.resolve_home(None, {}) == tmp_path / "user" / ".hermes"
    assert survey.resolve_home(None, {"HERMES_HOME": "  "}) == tmp_path / "user" / ".hermes"
    assert survey.resolve_home(None, {"HERMES_HOME": "~/h"}) == tmp_path / "user" / "h"


def test_main_reads_hermes_home(
    capsys: pytest.CaptureFixture[str],
    home: Path,
    make_db: Callable[[str | None], Db],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db = make_db(None)
    db.cell(db.session("s1"), "x = 1", "error", error="KeyError: x")
    db.close()
    other = tmp_path / "other"
    other.mkdir()
    monkeypatch.setenv("HERMES_HOME", str(home))
    assert survey.main(["--until", UNTIL]) == 0
    assert "cells 1  failures 1" in capsys.readouterr().out
    # --home wins over HERMES_HOME: the other home has no database.
    assert survey.main(["--home", str(other), "--until", UNTIL]) == 1
    err = capsys.readouterr().err
    assert "no state.db found" in err and str(other) not in err


def test_writes_only_the_json_path(
    capsys: pytest.CaptureFixture[str], home: Path, make_db: Callable[[str | None], Db]
) -> None:
    db = make_db(None)
    db.cell(db.session("s1"), "x = 1")
    db.close()
    before = sorted(home.parent.rglob("*"))
    assert survey.main(["--home", str(home), "--until", UNTIL]) == 0
    assert sorted(home.parent.rglob("*")) == before
    capsys.readouterr()


def test_unreadable_database_is_counted_not_named(
    capsys: pytest.CaptureFixture[str], home: Path, make_db: Callable[[str | None], Db]
) -> None:
    db = make_db(None)
    db.cell(db.session("s1"), "x = 1")
    db.close()
    broken = home / "profiles" / PROFILE / "state.db"
    broken.parent.mkdir(parents=True)
    broken.write_bytes(b"not a database")
    _, text, data = run(capsys, home)
    assert data is not None and data["skipped_databases"] == 1 and data["cells"] == 1
    assert "unreadable databases 1" in text and PROFILE not in text


def test_a_repeated_call_counts_once(
    capsys: pytest.CaptureFixture[str], home: Path, make_db: Callable[[str | None], Db]
) -> None:
    db = make_db(None)
    sid = db.session("s1")
    call_id = db.cell(sid, "x = 1", "error", error="KeyError: x")
    row = db.con.execute(
        "select tool_calls, timestamp from messages where role = 'assistant'"
    ).fetchone()
    child = db.session("s1-child")
    db.con.execute(
        "insert into messages (session_id, role, content, tool_calls, timestamp) "
        "values (?, 'assistant', '', ?, ?)",
        (child, row[0], row[1] + 5),
    )
    db.con.execute(
        "insert into messages (session_id, role, content, tool_call_id, tool_name, timestamp) "
        "values (?, 'tool', ?, ?, 'execute_code', ?)",
        (child, json.dumps({"status": "error", "error": "KeyError: x"}), call_id, row[1] + 6),
    )
    db.close()
    _, _, data = run(capsys, home)
    assert data is not None and (data["cells"], data["failures"]) == (1, 1)


def test_bad_arguments() -> None:
    with pytest.raises(SystemExit):
        survey.main(["--days", "0"])
    with pytest.raises(SystemExit):
        survey.main(["--until", "yesterday"])


def test_runs_as_a_module(home: Path, make_db: Callable[[str | None], Db]) -> None:
    db = make_db(None)
    db.cell(db.session("s1"), "x = 1", "error", error="KeyError: x")
    db.close()
    src = Path(survey.__file__).resolve().parents[1]
    env = {**os.environ, "PYTHONPATH": str(src)}
    done = subprocess.run(
        [sys.executable, "-m", "codekit.survey", "--home", str(home), "--until", UNTIL],
        capture_output=True,
        text=True,
        env=env,
        check=True,
    )
    assert "cells 1  failures 1" in done.stdout


def test_agent_code_errors() -> None:
    assert {
        "NameError",
        "UnboundLocalError",
        "AssertionError",
        "SyntaxError",
        "IndentationError",
        "TabError",
    } == survey.AGENT_CODE_ERRORS
    # Each is a built-in, so the label survives the privacy filter.
    assert all(survey.exception_label(n) == n for n in survey.AGENT_CODE_ERRORS)


def test_preventable_classification(
    capsys: pytest.CaptureFixture[str], home: Path, make_db: Callable[[str | None], Db]
) -> None:
    db = make_db(None)
    sid = db.session("s1")
    for name in sorted(survey.AGENT_CODE_ERRORS):
        db.cell(sid, "import sqlite3", "error", error=f"{name}: from the cell itself")
    db.cell(sid, "import sqlite3", "error", error=f"{CUSTOM_EXCEPTION}: x")  # (other)
    db.cell(sid, "import sqlite3", "error", error="no class named here")  # (none)
    db.cell(sid, "import sqlite3", "timeout")  # (timeout)
    db.cell(sid, "import sqlite3", "interrupted")  # (interrupted)
    db.cell(sid, "import sqlite3", "error", error="KeyError: 'k'")
    db.cell(sid, "import sqlite3", "success")
    db.close()
    _, text, data = run(capsys, home)
    assert data is not None
    row = family(data, "sqlite")
    assert (row["failures"], row["preventable_failures"], row["score"]) == (11, 5, 5)
    assert data["preventable_failures"] == 5
    assert "preventable failures 5 in 1 sessions; errors from the cell's own code 6" in text
    labels = {r["name"] for r in data["exceptions"]}
    assert {"(other)", "(none)", "(timeout)", "(interrupted)", "KeyError"} <= labels


def test_score_counts_only_preventable_failures(
    capsys: pytest.CaptureFixture[str], home: Path, make_db: Callable[[str | None], Db]
) -> None:
    db = make_db(None)
    for n in range(4):  # csv: 4 failures in 4 sessions, all the agent's own NameError
        db.cell(db.session(f"a{n}"), "csv.reader([])", "error", error="NameError: rows")
    for n in range(2):  # toml: 2 preventable failures in 2 sessions
        db.cell(db.session(f"b{n}"), "tomllib.loads(t)", "error", error="TOMLDecodeError: x")
    # base64: 3 preventable failures in one session; a NameError in another session
    # adds a failure but not a preventable session.
    one = db.session("c0")
    for _ in range(3):
        db.cell(one, "base64.b64decode(s)", "error", error="ValueError: x")
    db.cell(db.session("c1"), "base64.b64decode(s)", "error", error="NameError: s")
    db.close()
    _, _, data = run(capsys, home)
    assert data is not None
    csv_row, toml_row, b64 = (family(data, n) for n in ("csv", "toml", "base64/hash"))
    assert (csv_row["failures"], csv_row["sessions"], csv_row["score"]) == (4, 4, 0)
    assert (toml_row["preventable_failures"], toml_row["score"]) == (2, 4)
    assert (b64["failures"], b64["sessions"], b64["preventable_sessions"]) == (4, 2, 1)
    assert b64["score"] == 3
    ranked = [r["family"] for r in data["families"]]
    assert ranked[:2] == ["toml", "base64/hash"]
    assert ranked.index("csv") > ranked.index("base64/hash")


@pytest.mark.parametrize(
    "code",
    [
        "subprocess.run(['ls'])",
        "import subprocess\nout = subprocess.check_output('ls', shell=True)",
        "p = subprocess.Popen (cmd)",
        "os.system('make')",
        "os.popen('ls').read()",
        "os.execvp('git', args)",
        "os.spawnl(os.P_WAIT, '/bin/true')",
        "pty.spawn(['bash'])",
        "await asyncio.create_subprocess_exec('ls')",
        "await asyncio.create_subprocess_shell('ls')",
    ],
)
def test_bypass_needs_a_direct_process_call(code: str) -> None:
    assert survey.BYPASS.search(code)


@pytest.mark.parametrize(
    "code",
    [
        "import subprocess",  # an import alone runs nothing
        "import subprocess\nnote = 'subprocess'",
        "from subprocess import run",
        "except subprocess.CalledProcessError:\n    pass",
        "flags = subprocess.PIPE",
        "runner = os.system",  # a reference, not a call
        "spawn = os.posix_spawn",
        "terminal('ls')",
        "run(['git', 'status'])",
        "os.path.exists(p)",
        "my_os.system_name()",
        "sys.exit(1)",
    ],
)
def test_bypass_negatives(code: str) -> None:
    assert not survey.BYPASS.search(code)


def test_guard_bypass_counts(
    capsys: pytest.CaptureFixture[str], home: Path, make_db: Callable[[str | None], Db]
) -> None:
    db = make_db(None)
    one = db.session("s1")
    db.cell(one, "import subprocess\nsubprocess.run(['ls'])")
    db.cell(one, "import subprocess\nsubprocess.run(['ls'])", "error", error="OSError: x")
    db.cell(one, "import subprocess")  # import only: not a bypass
    two = db.session("s2")
    db.cell(two, "os.system('true')")
    db.cell(two, "terminal('ls')")
    db.close()
    _, text, data = run(capsys, home)
    assert data is not None
    assert data["guard_bypass"] == {"cells": 3, "sessions": 2, "failures": 1}
    assert family(data, "subprocess direct")["bypass_cells"] == 2
    assert family(data, "shell via terminal()")["bypass_cells"] == 0
    assert data["unclassified"]["cells"] == 2  # the import-only cell and os.system
    assert "guard bypass: cells 3, sessions 2, failed 1" in text


def _cell(session: tuple[int, str], at: float, failed: bool) -> survey.Cell:
    return survey.Cell(session, "x = 1", failed, "KeyError" if failed else None, None, at)


def test_recovery_orders_by_time_within_each_session() -> None:
    a, b, c = (0, "s1"), (1, "s1"), (0, "s2")  # b: same id, another profile
    cells = [
        _cell(a, 30, False),  # listed first, called last
        _cell(b, 11, True),
        _cell(a, 10, True),
        _cell(c, 12, True),
        _cell(a, 20, True),
        _cell(c, 13, False),
        _cell(c, 14, True),
    ]
    assert survey.recovery(cells) == [None, None, 2, 1, 1, None, None]


def test_recovery_breaks_ties_by_order() -> None:
    s = (0, "s")
    cells = [_cell(s, 5, True), _cell(s, 5, True), _cell(s, 5, False)]
    assert survey.recovery(cells) == [2, 1, None]


def test_cost_of_failure_across_sessions_and_profiles(
    capsys: pytest.CaptureFixture[str], home: Path, make_db: Callable[[str | None], Db]
) -> None:
    t = START + 2 * DAY
    code = "import sqlite3"
    main = make_db(None)
    s1 = main.session("s1")
    s2 = main.session("s2")
    main.cell(s1, code, "success", ts=t + 30)  # stored first, called last
    main.cell(s1, code, "error", ts=t + 10, error="KeyError: a")  # retries 2
    main.cell(s2, code, "error", ts=t + 14, error="NameError: n")  # retries 2, not preventable
    main.cell(s2, code, "error", ts=t + 15, error="KeyError: b")  # retries 1
    main.cell(s1, code, "error", ts=t + 20, error="KeyError: c")  # retries 1
    main.cell(s2, code, "success", ts=t + 16)
    main.cell(s2, code, "error", ts=t + 17, error="NameError: m")  # unrecovered
    main.close()
    work = make_db("work")
    same = work.session("s1")  # the same session id in another profile
    work.cell(same, code, "error", ts=t + 11, error="KeyError: d")  # unrecovered
    work.close()
    _, text, data = run(capsys, home)
    assert data is not None
    row = family(data, "sqlite")
    assert (row["failures"], row["preventable_failures"]) == (6, 4)
    assert row["mean_retries"] == round(4 / 3, 2)
    assert row["unrecovered_failures"] == 2
    line = next(line for line in text.splitlines() if line.startswith("sqlite "))
    assert line.split()[9:11] == ["1.3", "2"]


def test_cost_of_failure_uses_only_the_window(
    capsys: pytest.CaptureFixture[str], home: Path, make_db: Callable[[str | None], Db]
) -> None:
    db = make_db(None)
    sid = db.session("s1", started=START - 10 * DAY)
    code = "import sqlite3"
    db.cell(sid, code, "error", ts=START - 2, error="KeyError: a")  # before: not counted
    db.cell(sid, code, "success", ts=START - 1)  # before: recovers nothing
    db.cell(sid, code, "error", ts=START, error="KeyError: b")  # retries 2
    db.cell(sid, code, "error", ts=START + 1, error="KeyError: c")  # retries 1
    db.cell(sid, code, "success", ts=START + 2)
    db.cell(sid, code, "error", ts=END - 1, error="KeyError: d")  # unrecovered in the window
    db.cell(sid, code, "success", ts=END)  # after the window: does not recover it
    db.close()
    _, _, data = run(capsys, home)
    assert data is not None
    row = family(data, "sqlite")
    assert (row["failures"], row["mean_retries"], row["unrecovered_failures"]) == (3, 1.5, 1)


def test_no_recovered_failure_shows_a_dash(
    capsys: pytest.CaptureFixture[str], home: Path, make_db: Callable[[str | None], Db]
) -> None:
    db = make_db(None)
    db.cell(db.session("s1"), "import sqlite3", "error", error="KeyError: a")
    db.close()
    _, text, data = run(capsys, home)
    assert data is not None
    row = family(data, "sqlite")
    assert (row["mean_retries"], row["unrecovered_failures"]) == (None, 1)
    line = next(line for line in text.splitlines() if line.startswith("sqlite "))
    assert line.split()[9:11] == ["-", "1"]
    assert family(data, "csv")["mean_retries"] is None


def test_table_fits_in_120_columns(
    capsys: pytest.CaptureFixture[str], home: Path, make_db: Callable[[str | None], Db]
) -> None:
    db = make_db(None)
    sid = db.session("s1")
    for error in ("ModuleNotFoundError: x", "UnicodeDecodeError: x", "KeyError: x"):
        for n in range(1000):
            db.cell(sid, "import yaml", "error", ts=START + DAY + n, error=error)
    db.close()
    _, text, _ = run(capsys, home)
    assert max(len(line) for line in text.splitlines() if "github.com" not in line) <= 120
