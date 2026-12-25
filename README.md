# hermes-codekit

[![CI](https://github.com/butshouldwe/hermes-codekit/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/butshouldwe/hermes-codekit/actions/workflows/ci.yml)
[![CodSpeed](https://img.shields.io/endpoint?url=https://codspeed.io/badge.json)](https://codspeed.io/butshouldwe/hermes-codekit)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](https://github.com/butshouldwe/hermes-codekit/blob/main/LICENSE)
[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue.svg)](https://github.com/butshouldwe/hermes-codekit/blob/main/pyproject.toml)

Typed, tested helpers for the Python an agent writes inside a
[Hermes Agent](https://github.com/NousResearch/hermes-agent) `execute_code`
cell. Commands and file writes go through Hermes' own guarded tools, so
approvals and plugin hooks still apply.

- **Guarded by default.** In a cell, every command and write is a Hermes tool
  call. The library never falls back to `subprocess` on its own.
- **No runtime dependencies.** The cell interpreter has no third-party
  packages, so neither does the core.
- **Built from telemetry.** The helpers cover what agents hand-wrote most
  often across 18,354 `execute_code` calls.

## Quickstart

Install from GitHub. The package is not on PyPI yet.

```bash
pip install "hermes-codekit @ git+https://github.com/butshouldwe/hermes-codekit"
```

Outside Hermes, the helpers run locally, so you can try them in any Python
3.11+ shell on Linux. A local `replace_once` swaps the file in with Linux's
`renameat2`; elsewhere it raises `EditError`.

<!-- quickstart: CI installs the built wheel in a fresh environment and runs this block. -->
```python
import pathlib, tempfile
from codekit.data import parse_frontmatter
from codekit.edit import replace_once
from codekit.run import run

doc = parse_frontmatter("---\nname: demo\ntags: [cli, yaml]\n---\nBody text.\n")
print(doc.meta)  # {'name': 'demo', 'tags': ['cli', 'yaml']}, no PyYAML needed

path = pathlib.Path(tempfile.mkdtemp()) / "notes.md"
path.write_text("status: draft\n")
replace_once(str(path), [("status: draft", "status: final")])  # all or nothing
print(path.read_text(), end="")  # status: final

r = run(["git", "--version"])  # RunResult(returncode, output, stderr, timed_out)
print(r.returncode)  # 0
```

## Why use it in a cell

An agent writing Python in a cell tends to reach for `subprocess`, `open()`
and `import yaml`. The first two bypass the approvals and `pre_tool_call`
hooks that guard the agent's own tool calls. The third fails, because the cell
interpreter has no PyYAML. `codekit` gives the same conveniences without those
failures.

Inside a cell, `codekit` sends commands and writes through the cell's Hermes
tool RPC (`terminal`, `read_file`, `write_file`). Approvals, `pre_tool_call`
plugin hooks and `HERMES_WRITE_SAFE_ROOT` therefore still apply, and each call
uses one unit of the cell's tool-call budget.

```python
from codekit.run import run
from codekit.git import Git
from codekit.edit import replace_once
from codekit.data import parse_frontmatter, load_yaml, loads_json, loads_json_stream
from codekit.hermes.kanban import Board

r = run(["git", "status", "--porcelain=v1"], cwd=repo)  # RunResult, typed
r = run("make test", exact=True)  # stdout and stderr apart, byte-for-byte, or ToolError
Git(repo).ahead_behind("origin/main")  # (ahead, behind)
replace_once(path, [("old anchor", "new text")])  # all-or-nothing, overlap-aware
parse_frontmatter(open("SKILL.md").read()).meta  # no PyYAML needed
Board().tasks(status="ready")  # read-only kanban
run(["gh", "api", "user"]).json()  # one document, or JsonError naming the cause
loads_json_stream(jsonl_text)  # JSON Lines, jq output: a list of documents
```

`from codekit.compat import json_parse, shell_quote, retry` keeps the three
helpers that `hermes_tools` generates today.

## See findings after a file edit

In a Hermes cell, `replace_once` returns the findings from the guarded
`write_file` call. If lint fails or the language server reports diagnostics,
the edit emits one `EditLintWarning`, even if the same finding repeats. The
warning does not undo a successful write. A tool refusal still raises `ToolError`.

```python
from codekit.edit import replace_once

result = replace_once("settings.py", [("enabled = False", "enabled = True")])
if result.lint is not None:
    print(result.lint["status"])
```

`result.diagnostics` contains the language server text, and `result.warning`
contains any note from the file tool. `result.extra` holds the remaining
metadata, including keys added by result hooks. Local edits do not run a linter.

## Parse JSON from Hermes output

`loads_json` and `loads_json_stream` raise `JsonError` when they see Hermes's
complete truncation notice with its raw line breaks. This includes a cut
inside a quoted value or key, where the shortened output could still parse.
The error reports how much Hermes omitted and points to the notice.

In a cell, use `run(...).json()` or `run(...).json_stream()` to read the full
output when the terminal reply provides `full_output_path`. If there is no
full output file, rerun the command in smaller batches before parsing.
The parsers cannot detect a cut with a missing or changed notice. Escaped
notice text in JSON data still parses normally.

## Stream JSON Lines and inspect files

```python
from pathlib import Path
from codekit.data import iter_jsonl
from codekit.files import file_facts

path = Path("events.jsonl")
with path.open(encoding="utf-8") as lines:
    for record in iter_jsonl(lines):
        print(record)

facts = file_facts(path)
print(facts.sha256, oct(facts.mode), facts.size)
```

`iter_jsonl` yields one value per input line without reading ahead. It uses
the decoding rules of `loads_json` and rejects blank lines and multiline
records. A bad record raises `JsonError` with the 1-based input line in its
message. Use `loads_json_stream` instead for pretty-printed or whitespace-separated
documents you already have in memory.

On POSIX, `file_facts` reads a regular file in bounded chunks. It follows
symlinks and returns the raw SHA-256 hex digest, permission bits (including
special bits), and byte size. It opens the file read-only and raises `OSError`
on file errors. It does not promise a consistent snapshot of a file being
edited in place. `git.hash_file` instead returns the Git blob SHA-1.

## Read kanban rows

```python
from codekit.hermes.kanban import Board

for row in Board().tasks(status="ready", limit=3):
    print(row.id)  # Attribute access
    print(row["id"])  # Field lookup
```

Tasks and comments support `row.get("id")`. For an unknown field, `get`
returns its default and `row["field"]` raises `KeyError`.

The board opens read-only. It reads epoch seconds and ISO-format text as UTC
datetimes. Text without an offset is assumed to be UTC. An invalid timestamp
raises `KanbanError` with the row ID, column and value. Tasks are ordered newest
first before applying `limit`. Comments are ordered oldest first. Ties use
ascending ID in both lists.

## What each module guarantees

| Module | Guarantee |
| --- | --- |
| `run` | `RunResult(returncode, output, stderr, timed_out)`. A plain Hermes run merges streams the way the `terminal` tool does; `exact=True` returns stdout and stderr apart and byte-for-byte, checked against a length and sha256 taken in the shell, or raises `ToolError` when truncation, ANSI stripping, redaction or a result hook changed them, or when the shell has no sha256 tool. A run that times out is the exception: it returns its partial output unverified, with `timed_out=True`, so check `ok` before you rely on the output. |
| `git` | `git -C <repo>` plumbing; NUL-safe status parsing; `blob_sha1` equals `git hash-object`. |
| `edit` | Every anchor must occur exactly once, counting overlapping matches; no partial edit; line endings kept. The write is bound to the bytes the edit was made from, so a detected concurrent change raises `EditError` and nothing another writer wrote is lost; the write is verified on disk. Through Hermes, the bytes on disk after the guarded read must equal the snapshot, and Hermes refuses a write if the file changes after that read: that refusal raises `ToolError`. Catch `CodekitError` to handle both. File-system failures, such as the file being deleted mid-edit, raise `OSError`. Locally (Linux only), the new file swaps in atomically with `renameat2(RENAME_EXCHANGE)` and the swap is undone if it displaced anything but the snapshot. A symlink is written through. Not covered: a writer holding the file open from before the edit, whose later write lands on the replaced copy. |
| `data` | `loads_json` parses exactly one JSON document and accepts a UTF-8 BOM and raw control characters inside strings. `loads_json_stream` returns every whitespace-separated document (JSON Lines, `jq` output). Both raise `JsonError`, which is also a `json.JSONDecodeError`; every failure, invalid UTF-8 and too-deep nesting included, raises it. Its message names the cause (empty input, text before the JSON, trailing text, a second document, a malformed number) and quotes at most 40 characters of the input; positions index the text as passed. `RunResult.json()` and `.json_stream()` apply them to `output`. A zero-dependency YAML subset, tested against `yaml.safe_load`: it returns what PyYAML returns, or raises `YamlSubsetError`. Among what it refuses: number-like and time-like spellings that YAML 1.1 and 1.2 read differently, line breaks other than LF and CRLF, tabs outside comments and block scalars, and nesting deeper than 100 collections or than the caller's remaining Python stack allows. Only a stack within a few calls of Python's limit raises `RecursionError`, as `yaml.safe_load` would. Other scalars, booleans such as `yes` included, read as PyYAML reads them. A seeded differential fuzz test holds the contract. |
| `hermes.kanban` | Board resolution identical to Hermes `kanban_db_path` (held by a contract matrix); read-only SQLite. |

## Where the helper set comes from

18,354 `execute_code` calls across 943 sessions (2026-10-31 to 2026-11-30)
were ranked by the number of distinct sessions that hand-wrote the same
thing. 5.5% of the parseable results failed, and about a fifth of those
failures were ones a typed helper removes: wrong result keys, a missing
`yaml` module, missing environment variables.

## Find what to fix

`codekit.survey` ranks which kinds of `execute_code` work fail most in your
own Hermes sessions. It reads `state.db` and `profiles/*/state.db` under the
Hermes home (`--home`, else `HERMES_HOME`, else `~/.hermes`), pairs each cell
with its result, and sorts cells into families such as YAML parsing, git or
HTTP. The table marks the families codekit covers, so a high score on an
uncovered family points at a helper worth writing.

- **Score.** A family's score is its preventable failures times the distinct
  sessions that had a preventable failure in that family. A failure is
  preventable unless its exception is `NameError`, `UnboundLocalError`,
  `AssertionError`, `SyntaxError`, `IndentationError` or `TabError`. Those come
  from the cell's own code, so no helper can prevent them. Failures shown as
  `(other)`, `(none)`, `(timeout)` or `(interrupted)` count as preventable. The
  table still shows every failure and the failure rate.
- **Guard bypass.** A cell bypasses Hermes's guards when it calls a process or
  shell directly: `subprocess.run(...)`, `os.system(...)`, `os.popen(...)`,
  `os.exec*(...)`, `os.spawn*(...)`, `pty.spawn(...)` or
  `asyncio.create_subprocess_*(...)`. Such a cell skips Hermes approvals and
  `pre_tool_call` hooks even when it succeeds. `codekit.run` sends the same
  command through the guarded `terminal` tool. A call is required, so
  `import subprocess` alone does not count. The survey shows bypassing cells
  per family, and in total with their sessions and failures.
- **Cost of a failure.** Within one session, cells are ordered by call time. A
  failed cell's retries is the number of cells after it, up to and including
  the next successful cell, so a fix on the very next cell is 1. A failure with
  no later success in the session is unrecovered. Only cells inside the window
  count. Per family, the `retry` column is the mean retries over recovered
  preventable failures, and `unrec` counts unrecovered failures of any kind.

```bash
python -m codekit.survey                  # the last 30 days
python -m codekit.survey --days 7 --json survey.json
```

Privacy contract:

- Every database is opened read-only. The survey writes nothing except the
  file you name with `--json`.
- The output is counts only, including the ranking, bypass and retry figures.
  It never contains cell code, cell output, file
  paths, session ids, profile names, user names or host names. All profiles
  are added together.
- Exception names are shown only for Python built-in exceptions, codekit's own
  errors and a short standard-library allowlist. Any other name is counted as
  `(other)`.
- Missing module names are hidden unless you pass `--show-modules`, because a
  private package name can identify you.

To share your counts, read the output, then paste it into the
[survey issue form](https://github.com/butshouldwe/hermes-codekit/issues/new?template=survey.yml).

## How it is tested

- **Against real Hermes.** The `contract` CI job runs the helpers through the
  real `execute_code` RPC stub and server, in the official Hermes image pinned
  by digest.
- **As a stranger installs it.** CI builds the wheel, installs it in a fresh
  environment and runs the quickstart above.
- **Strict types and lint.** `mypy --strict` and Ruff cover source, tests and
  benchmarks.
- **Benchmarks only where they mean something.** Pure CPU hot paths are
  declared with their provenance in `bench/hot-paths.json`. Tool and network
  calls get contract tests, not benchmarks.

## Status

Pre-release (0.5.0). Every change to the shipped code raises the version, and
CI refuses one that does not, so `pip install --upgrade` at a newer revision
always replaces the installed copy. A Hermes-side registration seam, which would make `codekit`
importable in every cell, is a separate proposal.

## Contributing and security

Read [CONTRIBUTING.md](https://github.com/butshouldwe/hermes-codekit/blob/main/CONTRIBUTING.md)
before you open a pull request, and see `AGENTS.md` for the development loop.
This project follows a
[code of conduct](https://github.com/butshouldwe/hermes-codekit/blob/main/.github/CODE_OF_CONDUCT.md).
Report a security problem privately, as
[SECURITY.md](https://github.com/butshouldwe/hermes-codekit/blob/main/SECURITY.md)
describes.

MIT licensed.
