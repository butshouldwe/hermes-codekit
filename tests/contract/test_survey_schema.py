"""``codekit.survey`` against a state.db that Hermes's own writer produced.

Hermes's ``SessionDB`` records the session, the assistant's ``execute_code`` tool call and
the tool's result, and the real ``execute_code`` tool produces the result JSON. If Hermes
changes its schema, its tool-call format or its result shape, the counts here change and
the test fails.
"""

from __future__ import annotations

import datetime as dt
import importlib
import json
import warnings
from pathlib import Path
from typing import Any

import pytest

from codekit import survey

pytestmark = pytest.mark.contract

# Written in this order, so the success comes last: Hermes's message timestamps decide
# each failure's retries.
CELLS = {
    "fails": "import json\njson.loads('{')",
    "custom": "class PrivateWidgetError(Exception): pass\nraise PrivateWidgetError('x')",
    "ok": "import json\nprint(json.loads('[1]'))",
}


def _session_db(home: Path) -> Any:
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", DeprecationWarning)
        hermes_state = importlib.import_module("hermes_state")
        return hermes_state.SessionDB(db_path=home / "state.db")


def _result(status: str, output: str, error: str | None = None) -> str:
    body: dict[str, Any] = {"status": status, "output": output, "tool_calls_made": 0}
    if error is not None:
        body["error"] = error
    return json.dumps(body, ensure_ascii=False)


TRACEBACK = 'Traceback (most recent call last):\n  File "<cell>", line 2, in <module>\n'
RESULTS = {
    "ok": _result("success", "[1]\n"),
    "fails": _result(
        "error", "", TRACEBACK + "json.decoder.JSONDecodeError: Expecting property name"
    ),
    "custom": _result("error", "", TRACEBACK + "__main__.PrivateWidgetError: x"),
}


def test_survey_reads_what_hermes_writes(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    home = tmp_path / "home"
    (home / "profiles" / "second").mkdir(parents=True)
    dbs = [_session_db(home), _session_db(home / "profiles" / "second")]
    try:
        for n, db in enumerate(dbs):
            sid = db.create_session(f"survey-contract-{n}", source="cli")
            for name, code in CELLS.items():
                if n == 1 and name == "custom":
                    continue
                call_id = f"call_{n}_{name}"
                call = {
                    "id": call_id,
                    "type": "function",
                    "function": {"name": "execute_code", "arguments": json.dumps({"code": code})},
                }
                db.append_message(sid, "assistant", content="", tool_calls=[call])
                db.append_message(
                    sid,
                    "tool",
                    content=RESULTS[name],
                    tool_name="execute_code",
                    tool_call_id=call_id,
                )
        # Read while Hermes still holds the databases open, as on a live host.
        out = tmp_path / "survey.json"
        until = (dt.datetime.now(dt.UTC) + dt.timedelta(minutes=5)).isoformat()
        exit_code = survey.main(
            ["--home", str(home), "--days", "1", "--until", until, "--json", str(out)]
        )
    finally:
        for db in dbs:
            db.close()
    text = capsys.readouterr().out
    assert exit_code == 0
    data = json.loads(out.read_text())
    assert (data["cells"], data["failures"], data["sessions"]) == (5, 3, 2)
    assert data["unpaired_calls"] == 0 and data["skipped_databases"] == 0
    found = {r["name"]: r["failures"] for r in data["exceptions"]}
    assert found == {"JSONDecodeError": 2, "(other)": 1}
    json_row = next(r for r in data["families"] if r["family"] == "json parse")
    assert (json_row["cells"], json_row["failures"], json_row["sessions"]) == (4, 2, 2)
    assert (json_row["preventable_failures"], json_row["score"]) == (2, 4)
    # Profile 0: fails, custom, ok gives retries 2; profile 1: fails, ok gives 1.
    assert (json_row["mean_retries"], json_row["unrecovered_failures"]) == (1.5, 0)
    assert data["guard_bypass"] == {"cells": 0, "sessions": 0, "failures": 0}
    assert "PrivateWidgetError" not in text and "survey-contract" not in text
