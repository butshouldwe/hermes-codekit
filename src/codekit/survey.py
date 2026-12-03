"""Rank which kinds of ``execute_code`` cell work fail most in your own Hermes sessions.

Run ``python -m codekit.survey`` (or ``codekit-survey``). The survey reads every Hermes
session database under the Hermes home: ``state.db`` and ``profiles/*/state.db``. The home
is ``--home``, else ``HERMES_HOME``, else ``~/.hermes``.

A cell is one ``execute_code`` tool call that has a stored result with a ``status``. It
fails when that status is not ``success``. Each cell is sorted into families by what its
code does, such as YAML parsing, git or HTTP; a cell can be in several families, or in
none (unclassified). Families codekit covers are marked, so the families that rank high
and are not covered show which helpers would help most.

Ranking
-------
A failure is *preventable* unless its shown exception label is in ``AGENT_CODE_ERRORS``
(``NameError``, ``AssertionError``, ``SyntaxError`` and the like). Those come from the
cell's own code, so no helper can prevent them. ``(other)``, ``(none)``, ``(timeout)`` and
``(interrupted)`` count as preventable. A family's score is its preventable failures times
the distinct sessions that had a preventable failure in that family, so a failure many
sessions share ranks above one session's long streak. Families are ranked by score.

Guard bypass
------------
A cell *bypasses* Hermes's guards when its code calls a process or shell directly
(``subprocess.run(...)``, ``os.system(...)``, ``os.exec*(...)``, ``pty.spawn(...)`` and
the others in ``BYPASS``) instead of using the ``terminal`` tool. Such a cell skips Hermes
approvals and ``pre_tool_call`` hooks even when it succeeds. A call is required:
``import subprocess`` alone, or ``from subprocess import run``, does not count.

Cost of a failure
-----------------
Within one session, cells are ordered by call time. A failed cell's *retries* is the
number of cells after it, up to and including the next successful cell, so a fix on the
very next cell is 1. A failed cell with no later successful cell in the session is
*unrecovered*. Only cells inside the window count, so a success after the window ends does
not recover a failure. Per family the survey shows the mean retries over recovered
preventable failures, and the number of unrecovered failures (preventable or not).

Privacy contract
----------------
The output is counts only, so you can share it.

- Every database is opened read-only (an SQLite ``mode=ro`` URI). The survey writes
  nothing, except the JSON file you name with ``--json``.
- The text and JSON output never contain cell code, cell output, file paths, session ids,
  profile names, user names or host names. All profiles are added together.
- The ranking, guard-bypass and cost-of-failure figures are counts and means of counts.
- An exception class name is shown only when it is a Python built-in exception, a codekit
  error, or on the short standard-library allowlist in ``STDLIB_EXCEPTIONS``. Any other
  name, such as a class from your own code, is counted as ``(other)``.
- Missing module names (from ``No module named 'x'``) are shown only with
  ``--show-modules``, because a private package name can identify its owner. Without the
  flag, only their count is shown.

Read the output before you share it.
"""

from __future__ import annotations

import argparse
import builtins
import datetime as dt
import json
import os
import re
import sqlite3
import sys
from collections import Counter
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from codekit import __version__, errors

SCHEMA_VERSION = 2
ISSUE_URL = "https://github.com/butshouldwe/hermes-codekit/issues/new?template=survey.yml"


@dataclass(frozen=True)
class Family:
    """A kind of cell work, recognised by a regular expression over the cell's code."""

    name: str
    covered: bool  # a codekit helper does this today
    pattern: re.Pattern[str]


FAMILIES: tuple[Family, ...] = (
    Family(
        "yaml/frontmatter",
        True,
        re.compile(r"\bimport\s+yaml\b|\byaml\.(safe_)?load\b|frontmatter|\bload_yaml\b"),
    ),
    Family(
        "text edit+write",
        True,
        re.compile(r"\breplace_once\b|\.replace\((?s:.*)(write_text\(|write_file\(|\.write\()"),
    ),
    Family(
        "shell via terminal()",
        True,
        re.compile(r"\bterminal\(|\bcodekit\.run\b|\bfrom codekit\.run\b"),
    ),
    Family("git", True, re.compile(r"[\"'`]\s*(/usr/bin/)?git(\s|[\"'`]\s*,)|\bGit\(")),
    Family("kanban db", True, re.compile(r"kanban\.db|codekit\.hermes\.kanban")),
    Family(
        "json parse",
        True,
        re.compile(r"\bjson\.loads?\(|\bjson_parse\(|\bloads_json(_stream)?\("),
    ),
    Family("sqlite", False, re.compile(r"\bsqlite3\b")),
    Family(
        "http fetch",
        False,
        re.compile(r"\burllib\.request\b|\burlopen\(|\brequests\.|\bhttpx\b|http\.client"),
    ),
    Family("web_search/extract", False, re.compile(r"\bweb_search\(|\bweb_extract\(")),
    Family(
        "file walk/glob",
        False,
        re.compile(r"\bos\.walk\(|\bglob\(|\.rglob\(|\.iterdir\(|\bsearch_files\("),
    ),
    Family("file read", False, re.compile(r"\.read_text\(|\bread_file\(|\bopen\(")),
    Family("subprocess direct", False, re.compile(r"\bsubprocess\.")),
    Family("datetime/tz", False, re.compile(r"\bdatetime\b|\bzoneinfo\b|\btimezone\b")),
    Family("csv", False, re.compile(r"\bcsv\.")),
    Family("toml", False, re.compile(r"\btomllib\b|\btoml\.")),
    Family("github cli (gh)", False, re.compile(r"[\"'`]\s*gh\s+(api|pr|run|issue)\b")),
    Family("regex parse", False, re.compile(r"\bre\.(findall|search|match|finditer|sub)\(")),
    Family("markdown tables", False, re.compile(r"\|\s*-{3,}")),
    Family(
        "html parse",
        False,
        re.compile(r"\bhtml\.parser\b|\bBeautifulSoup\b|<a\s+href|\bHTMLParser\b"),
    ),
    Family("base64/hash", False, re.compile(r"\bbase64\.|\bhashlib\.")),
    Family("assert guards", False, re.compile(r"^\s*assert\s", re.M)),
)

# Standard-library exception names safe to show. Short and explicit: a name shown here
# names a library type, never something a user wrote.
STDLIB_EXCEPTIONS = frozenset(
    {
        "JSONDecodeError",  # json
        "OperationalError",  # sqlite3
        "IntegrityError",
        "DatabaseError",
        "ProgrammingError",
        "InterfaceError",
        "CalledProcessError",  # subprocess
        "TimeoutExpired",
        "SubprocessError",
        "HTTPError",  # urllib.error
        "URLError",
        "TOMLDecodeError",  # tomllib
        "ZoneInfoNotFoundError",  # zoneinfo
        "ParseError",  # xml.etree.ElementTree
        "SameFileError",  # shutil
        "CancelledError",  # asyncio
        "SSLError",  # ssl
        "SSLCertVerificationError",
        "UnpicklingError",  # pickle
    }
)
BUILTIN_EXCEPTIONS = frozenset(
    name
    for name, obj in vars(builtins).items()
    if isinstance(obj, type) and issubclass(obj, BaseException)
)
CODEKIT_EXCEPTIONS = frozenset(
    name
    for name, obj in vars(errors).items()
    if isinstance(obj, type) and issubclass(obj, errors.CodekitError)
)
ALLOWED_EXCEPTIONS = BUILTIN_EXCEPTIONS | STDLIB_EXCEPTIONS | CODEKIT_EXCEPTIONS

# Failures that come from the cell's own code: a name it never defined, its own assert,
# code that does not parse. A library helper cannot prevent them, so they do not count
# towards a family's score. Every name here is a built-in, so it is always shown.
AGENT_CODE_ERRORS = frozenset(
    {
        "NameError",
        "UnboundLocalError",
        "AssertionError",
        "SyntaxError",
        "IndentationError",
        "TabError",
    }
)

# A direct process or shell call, which skips the terminal tool and so Hermes's approvals
# and hooks. A call is required: an import, or a mention without "(", does not count.
BYPASS = re.compile(
    r"\bsubprocess\.(run|Popen|call|check_call|check_output|getoutput|getstatusoutput)\s*\("
    r"|\bos\.(system|popen|exec\w*|spawn\w*|posix_spawnp?)\s*\("
    r"|\bpty\.spawn\s*\("
    r"|\basyncio\.create_subprocess_(exec|shell)\s*\("
)

OTHER = "(other)"
# Labels for a failure whose output names no exception, by result status.
_STATUS_LABELS = {"timeout": "(timeout)", "interrupted": "(interrupted)"}
NO_EXCEPTION = "(none)"

_EXCEPTION = re.compile(r"^(\w+(?:\.\w+)*(?:Error|Exception|Exit|Interrupt))\b", re.M)
_MISSING_MODULE = re.compile(r"No module named '([\w.]+)'")
_DAY = 86400.0
_WIDTH = 120  # the text table's target width
# A result can land after the window ends; look this far past it for one.
_RESULT_GRACE = _DAY

_CELL_QUERY = """
select role, tool_call_id, tool_calls, timestamp,
  case when role = 'tool' and json_valid(content)
    then json_extract(content, '$.status') end,
  case when role = 'tool' and json_valid(content)
    and json_extract(content, '$.status') != 'success'
    then substr(coalesce(json_extract(content, '$.error'), '') || char(10)
      || coalesce(json_extract(content, '$.output'), ''), -4000) end
from messages
where session_id = ? and timestamp >= ? and timestamp < ?
  and ((role = 'assistant' and tool_calls like '%execute_code%')
    or (role = 'tool' and tool_name = 'execute_code'))
order by timestamp, id
"""


def exception_label(name: str) -> str:
    """Return ``name`` if the privacy contract lets it be shown, else ``(other)``."""
    return name if name in ALLOWED_EXCEPTIONS else OTHER


def failure_cause(status: str, tail: str) -> tuple[str, str | None]:
    """Return the shown exception label and the raw missing-module name for a failed cell."""
    found = _EXCEPTION.findall(tail)
    if found:
        label = exception_label(found[-1].rsplit(".", 1)[-1])
    else:
        label = _STATUS_LABELS.get(status, NO_EXCEPTION)
    missing = _MISSING_MODULE.findall(tail)
    return label, (missing[-1].split(".")[0] if missing else None)


@dataclass(frozen=True)
class Cell:
    """One paired ``execute_code`` call. ``session`` is an opaque key, never shown."""

    session: tuple[int, str]
    code: str
    failed: bool
    exception: str | None  # a shown label, already filtered
    module: str | None  # raw; shown only with --show-modules
    at: float = 0.0  # call time; orders cells within a session, never shown

    @property
    def preventable(self) -> bool:
        """A failure a helper could prevent: any failure not in ``AGENT_CODE_ERRORS``."""
        return self.failed and self.exception not in AGENT_CODE_ERRORS

    @property
    def bypasses(self) -> bool:
        """The code calls a process or shell directly, outside the terminal tool."""
        return BYPASS.search(self.code) is not None


def resolve_home(arg: str | None, environ: Mapping[str, str]) -> Path:
    """``--home``, else ``HERMES_HOME``, else ``~/.hermes``."""
    raw = arg if arg else environ.get("HERMES_HOME", "").strip()
    if raw:
        return Path(os.path.expandvars(raw)).expanduser()
    return Path.home() / ".hermes"


def find_databases(home: Path) -> list[Path]:
    """The home's ``state.db`` and every ``profiles/*/state.db`` that exists."""
    found = [home / "state.db", *sorted((home / "profiles").glob("*/state.db"))]
    return [p for p in found if p.is_file()]


def connect_read_only(path: Path) -> sqlite3.Connection:
    """Open ``path`` with a ``mode=ro`` URI; ``as_uri`` escapes ``?`` and ``#`` in the path."""
    return sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)


def _calls(raw: str | None) -> Iterator[tuple[list[str], str]]:
    """Yield (call ids, code) for each execute_code call in a ``tool_calls`` JSON value."""
    try:
        calls = json.loads(raw or "[]")
    except ValueError:
        return
    if not isinstance(calls, list):
        return
    for call in calls:
        if not isinstance(call, dict):
            continue
        fn = call.get("function")
        if not isinstance(fn, dict) or fn.get("name") != "execute_code":
            continue
        args: Any = fn.get("arguments")
        if isinstance(args, str):
            try:
                args = json.loads(args or "{}")
            except ValueError:
                args = {}
        code = args.get("code") if isinstance(args, dict) else None
        ids = [i for i in (call.get("id"), call.get("call_id")) if isinstance(i, str) and i]
        if ids:
            yield ids, code if isinstance(code, str) else ""


def read_cells(
    con: sqlite3.Connection, db: int, since: float, until: float
) -> tuple[list[Cell], int]:
    """Paired cells whose call falls in ``[since, until)``, and the count of unpaired calls."""
    sessions = [
        row[0] for row in con.execute("select id from sessions where started_at < ?", (until,))
    ]
    cells: list[Cell] = []
    seen: set[str] = set()  # a call id is counted once, even if a transcript repeats it
    unpaired = 0
    for sid in sessions:
        pending: dict[str, tuple[list[str], str, float]] = {}
        results: dict[str, tuple[str, str]] = {}
        rows = con.execute(_CELL_QUERY, (sid, since, until + _RESULT_GRACE))
        for role, call_id, raw, ts, status, tail in rows:
            if role == "tool":
                # Keep the first result with a status: a rewritten row may hold a stub.
                if isinstance(call_id, str) and isinstance(status, str):
                    results.setdefault(call_id, (status, tail or ""))
                continue
            if ts >= until:
                continue
            for ids, code in _calls(raw):
                if seen.isdisjoint(ids):
                    seen.update(ids)
                    pending[ids[0]] = (ids, code, ts)
        for ids, code, ts in pending.values():
            result = next((results[i] for i in ids if i in results), None)
            if result is None:
                unpaired += 1
                continue
            status, tail = result
            failed = status != "success"
            exception, module = failure_cause(status, tail) if failed else (None, None)
            cells.append(Cell((db, sid), code, failed, exception, module, ts))
    return cells, unpaired


def recovery(cells: Sequence[Cell]) -> list[int | None]:
    """Each cell's retries, in input order: ``None`` for a success or an unrecovered failure.

    Cells are grouped by session and ordered by call time (input order breaks ties). A
    failed cell's retries is the number of cells after it in its session, up to and
    including the next successful one. Pass every cell of the window at once.
    """
    by_session: dict[tuple[int, str], list[int]] = {}
    for index, cell in enumerate(cells):
        by_session.setdefault(cell.session, []).append(index)
    out: list[int | None] = [None] * len(cells)
    for indices in by_session.values():
        order = sorted(indices, key=lambda i: (cells[i].at, i))
        next_success: int | None = None  # position in ``order`` of the next success
        for pos in range(len(order) - 1, -1, -1):
            cell = cells[order[pos]]
            if not cell.failed:
                next_success = pos
            elif next_success is not None:
                out[order[pos]] = next_success - pos
    return out


@dataclass
class _Tally:
    cells: int = 0
    failures: int = 0
    sessions: set[tuple[int, str]] = field(default_factory=set)
    exceptions: Counter[str] = field(default_factory=Counter)
    preventable: int = 0
    preventable_sessions: set[tuple[int, str]] = field(default_factory=set)
    bypass: int = 0
    bypass_sessions: set[tuple[int, str]] = field(default_factory=set)
    bypass_failures: int = 0
    recovered: int = 0  # recovered preventable failures
    retries: int = 0  # their retries, summed
    unrecovered: int = 0  # failures, preventable or not, with no later success

    def add(self, cell: Cell, retries: int | None = None) -> None:
        self.cells += 1
        self.sessions.add(cell.session)
        if cell.bypasses:
            self.bypass += 1
            self.bypass_sessions.add(cell.session)
            self.bypass_failures += cell.failed
        if cell.failed:
            self.failures += 1
            if cell.exception:
                self.exceptions[cell.exception] += 1
            if retries is None:
                self.unrecovered += 1
            if cell.preventable:
                self.preventable += 1
                self.preventable_sessions.add(cell.session)
                if retries is not None:
                    self.recovered += 1
                    self.retries += retries

    @property
    def score(self) -> int:
        return self.preventable * len(self.preventable_sessions)

    @property
    def mean_retries(self) -> float | None:
        return round(self.retries / self.recovered, 2) if self.recovered else None


@dataclass
class Report:
    """The survey's aggregates. Holds counts and allowed labels, and module names apart."""

    start: float
    end: float
    days: int
    total: _Tally = field(default_factory=_Tally)
    unclassified: _Tally = field(default_factory=_Tally)
    families: dict[str, _Tally] = field(
        default_factory=lambda: {f.name: _Tally() for f in FAMILIES}
    )
    exception_sessions: dict[str, set[tuple[int, str]]] = field(default_factory=dict)
    modules: Counter[str] = field(default_factory=Counter)
    missing_module_failures: int = 0
    unpaired: int = 0
    skipped_databases: int = 0

    def add(self, cell: Cell, retries: int | None = None) -> None:
        self.total.add(cell, retries)
        if cell.failed and cell.exception:
            self.exception_sessions.setdefault(cell.exception, set()).add(cell.session)
        if cell.failed and cell.module:
            self.missing_module_failures += 1
            self.modules[cell.module] += 1
        hit = False
        for family in FAMILIES:
            if family.pattern.search(cell.code):
                hit = True
                self.families[family.name].add(cell, retries)
        if not hit:
            self.unclassified.add(cell, retries)

    def family_rows(self) -> list[dict[str, Any]]:
        weeks = self.days / 7
        rows: list[dict[str, Any]] = []
        for family in FAMILIES:
            t = self.families[family.name]
            rows.append(
                {
                    "family": family.name,
                    "covered": family.covered,
                    "cells": t.cells,
                    "failures": t.failures,
                    "failure_rate": round(t.failures / t.cells, 4) if t.cells else 0.0,
                    "sessions": len(t.sessions),
                    "failures_per_week": round(t.failures / weeks, 2),
                    "preventable_failures": t.preventable,
                    "preventable_sessions": len(t.preventable_sessions),
                    "score": t.score,
                    "bypass_cells": t.bypass,
                    "mean_retries": t.mean_retries,
                    "unrecovered_failures": t.unrecovered,
                    "top_exceptions": [[k, v] for k, v in _ranked(t.exceptions)[:3]],
                }
            )
        rows.sort(
            key=lambda r: (
                -r["score"],
                -r["preventable_failures"],
                -r["failures"],
                -r["cells"],
                r["family"],
            )
        )
        return rows

    def exception_rows(self) -> list[dict[str, Any]]:
        return [
            {"name": k, "failures": v, "sessions": len(self.exception_sessions[k])}
            for k, v in _ranked(self.total.exceptions)
        ]


def _ranked(counter: Counter[str]) -> list[tuple[str, int]]:
    return sorted(counter.items(), key=lambda kv: (-kv[1], kv[0]))


def survey(databases: Sequence[Path], start: float, end: float, days: int) -> Report:
    """Read every database and add up its cells."""
    report = Report(start, end, days)
    window: list[Cell] = []
    for db, path in enumerate(databases):
        try:
            con = connect_read_only(path)
            try:
                cells, unpaired = read_cells(con, db, start, end)
            finally:
                con.close()
        except sqlite3.Error:
            # The message can name the path, so it is not shown.
            report.skipped_databases += 1
            continue
        report.unpaired += unpaired
        window.extend(cells)
    for cell, retries in zip(window, recovery(window), strict=True):
        report.add(cell, retries)
    return report


def _stamp(t: float) -> str:
    return dt.datetime.fromtimestamp(t, dt.UTC).strftime("%Y-%m-%dT%H:%MZ")


def _rate(failures: int, cells: int) -> float:
    return failures / cells if cells else 0.0


def to_json(report: Report, show_modules: bool) -> dict[str, Any]:
    """The aggregates as a JSON-ready dict."""
    t = report.total
    out: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "codekit_version": __version__,
        "window": {"start": _stamp(report.start), "end": _stamp(report.end), "days": report.days},
        "cells": t.cells,
        "failures": t.failures,
        "failure_rate": round(_rate(t.failures, t.cells), 4),
        "sessions": len(t.sessions),
        "preventable_failures": t.preventable,
        "preventable_sessions": len(t.preventable_sessions),
        "unpaired_calls": report.unpaired,
        "skipped_databases": report.skipped_databases,
        "unclassified": {
            "cells": report.unclassified.cells,
            "failures": report.unclassified.failures,
        },
        "families": report.family_rows(),
        "exceptions": report.exception_rows(),
        "agent_code_errors": sorted(AGENT_CODE_ERRORS),
        "guard_bypass": {
            "cells": t.bypass,
            "sessions": len(t.bypass_sessions),
            "failures": t.bypass_failures,
        },
        "missing_module_failures": report.missing_module_failures,
    }
    if show_modules:
        out["missing_modules"] = dict(_ranked(report.modules))
    return out


def render_text(report: Report, show_modules: bool) -> str:
    """The aggregates as the printed report."""
    t = report.total
    lines = [
        f"window {_stamp(report.start)} .. {_stamp(report.end)} ({report.days} days)  "
        f"cells {t.cells}  failures {t.failures} ({100 * _rate(t.failures, t.cells):.1f}%)  "
        f"sessions {len(t.sessions)}",
        f"preventable failures {t.preventable} in {len(t.preventable_sessions)} sessions; "
        f"errors from the cell's own code {t.failures - t.preventable}",
        f"guard bypass: cells {t.bypass}, sessions {len(t.bypass_sessions)}, "
        f"failed {t.bypass_failures} (direct process calls skip Hermes approvals and hooks)",
        f"unclassified cells {report.unclassified.cells}, failures "
        f"{report.unclassified.failures}; calls without a readable result {report.unpaired}"
        + (
            f"; unreadable databases {report.skipped_databases}" if report.skipped_databases else ""
        ),
        "",
        "prev: preventable failures; psess: sessions with one; score: prev x psess; "
        "bypass: cells that call a process directly;",
        "retry: mean cells to the next success after a preventable failure; "
        "unrec: failures never followed by a success",
        "",
        f"{'family':20} {'cov':3} {'cells':>6} {'fail':>5} {'rate':>6} {'prev':>5} "
        f"{'psess':>5} {'score':>7} {'bypass':>6} {'retry':>5} {'unrec':>5}  top exceptions",
    ]
    for r in report.family_rows():
        retry = "-" if r["mean_retries"] is None else f"{r['mean_retries']:.1f}"
        line = (
            f"{r['family']:20} {'yes' if r['covered'] else 'no':3} {r['cells']:6d} "
            f"{r['failures']:5d} {100 * r['failure_rate']:5.1f}% "
            f"{r['preventable_failures']:5d} {r['preventable_sessions']:5d} {r['score']:7d} "
            f"{r['bypass_cells']:6d} {retry:>5} {r['unrecovered_failures']:5d} "
        )
        # As many top exceptions as fit in _WIDTH columns; the JSON has all three.
        for n, (k, v) in enumerate(r["top_exceptions"]):
            shown = f"{',' if n else ''} {k} {v}"
            if n and len(line) + len(shown) > _WIDTH:
                break
            line += shown
        lines.append(line.rstrip())
    lines += ["", "failures by exception class (failures, sessions):"]
    rows = report.exception_rows()
    lines += [f"  {r['name']:28} {r['failures']:5d} {r['sessions']:5d}" for r in rows]
    if not rows:
        lines.append("  none")
    lines.append("")
    if show_modules:
        named = ", ".join(f"{k} {v}" for k, v in _ranked(report.modules)) or "none"
        lines.append(f"missing modules (failures): {named}")
    else:
        lines.append(
            f"missing-module failures: {report.missing_module_failures} "
            "(names hidden; --show-modules shows them)"
        )
    lines += [
        "",
        f"Read this output, then share it if you like: {ISSUE_URL}",
    ]
    return "\n".join(lines) + "\n"


def _until(text: str) -> dt.datetime:
    try:
        when = dt.datetime.fromisoformat(text)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"not an ISO 8601 time: {text!r}") from exc
    return when if when.tzinfo else when.replace(tzinfo=dt.UTC)


def _days(text: str) -> int:
    try:
        days = int(text)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"not a whole number of days: {text!r}") from exc
    if days < 1:
        raise argparse.ArgumentTypeError("--days must be 1 or more")
    return days


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m codekit.survey",
        description="Rank which kinds of execute_code cell work fail most in your Hermes "
        "sessions. Reads state.db files read-only and prints counts only.",
    )
    parser.add_argument("--home", help="Hermes home (default: HERMES_HOME, else ~/.hermes)")
    parser.add_argument("--days", type=_days, default=30, help="window length (default 30)")
    parser.add_argument("--until", type=_until, help="window end, ISO 8601 (default: now, UTC)")
    parser.add_argument("--json", metavar="PATH", help="also write the aggregates to PATH")
    parser.add_argument(
        "--show-modules",
        action="store_true",
        help="show missing module names (a private package name can identify you)",
    )
    args = parser.parse_args(argv)
    end_at: dt.datetime = args.until or dt.datetime.now(dt.UTC)
    end = end_at.timestamp()
    start = end - args.days * _DAY
    databases = find_databases(resolve_home(args.home, os.environ))
    if not databases:
        print(
            "no state.db found in the Hermes home (set HERMES_HOME or pass --home)", file=sys.stderr
        )
        return 1
    report = survey(databases, start, end, args.days)
    sys.stdout.write(render_text(report, args.show_modules))
    if args.json:
        with open(args.json, "w", encoding="utf-8") as handle:
            json.dump(to_json(report, args.show_modules), handle, indent=1)
            handle.write("\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
