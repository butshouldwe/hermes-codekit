# hermes-codekit

Typed, tested helpers for Python that runs inside a Hermes `execute_code` cell.

The core is provider-neutral and has no runtime dependencies, because the
`execute_code` kernel interpreter has no third-party packages.

The helper set comes from telemetry. 18,354 `execute_code` calls across 943
sessions (2026-10-31 to 2026-11-30) were ranked by the number of distinct
sessions that hand-wrote the same thing. 5.5% of the parseable results failed,
and about a fifth of those failures were ones a typed helper removes (wrong
result keys, a missing `yaml` module, missing environment variables).

## Guarded by default

Inside a cell, `codekit` sends commands and writes through the cell's Hermes
tool RPC (`terminal`, `read_file`, `write_file`). Approvals, `pre_tool_call`
plugin hooks and `HERMES_WRITE_SAFE_ROOT` therefore still apply, and each call
uses one unit of the cell's tool-call budget. The library never falls back to
`subprocess` on its own. Outside Hermes, a local backend runs commands directly.

```python
from codekit.run import run
from codekit.git import Git
from codekit.edit import replace_once
from codekit.data import parse_frontmatter, load_yaml
from codekit.hermes.kanban import Board

r = run(["git", "status", "--porcelain=v1"], cwd=repo)  # RunResult, typed
r = run("make test", exact=True)  # stdout and stderr apart, byte-for-byte, or ToolError
Git(repo).ahead_behind("origin/main")  # (ahead, behind)
replace_once(path, [("old anchor", "new text")])  # all-or-nothing, overlap-aware
parse_frontmatter(open("SKILL.md").read()).meta  # no PyYAML needed
Board().tasks(status="ready")  # read-only kanban
```

`from codekit.compat import json_parse, shell_quote, retry` keeps the three
helpers that `hermes_tools` generates today.

## What each module guarantees

| Module | Guarantee |
| --- | --- |
| `run` | `RunResult(returncode, output, stderr, timed_out)`. A plain Hermes run merges streams the way the `terminal` tool does; `exact=True` returns stdout and stderr apart and byte-for-byte, checked against a length and sha256 taken in the shell, or raises `ToolError` when truncation, ANSI stripping, redaction or a result hook changed them, or when the shell has no sha256 tool. |
| `git` | `git -C <repo>` plumbing; NUL-safe status parsing; `blob_sha1` equals `git hash-object`. |
| `edit` | Every anchor must occur exactly once, counting overlapping matches; no partial edit; line endings kept. The write is bound to the bytes the edit was made from, so a concurrent change raises `EditError` and nothing another writer wrote is lost; the write is verified on disk. Through Hermes, the bytes on disk after the guarded read must equal the snapshot, and Hermes refuses a write if the file changes after that read. Locally (Linux only), the new file swaps in atomically with `renameat2(RENAME_EXCHANGE)` and the swap is undone if it displaced anything but the snapshot. A symlink is written through. Not covered: a writer holding the file open from before the edit, whose later write lands on the replaced copy. |
| `data` | A zero-dependency YAML subset that returns what `yaml.safe_load` returns, or raises `YamlSubsetError`. It refuses scalars that YAML 1.1 and 1.2 read differently. |
| `hermes.kanban` | Board resolution identical to Hermes `kanban_db_path` (held by a contract matrix); read-only SQLite. |

## Status

Pre-release (0.0.1). Not yet published as a wheel. A cell can use it today by
putting the checkout's `src/` on `sys.path`. A Hermes-side registration seam,
which would make it importable in every cell, is a separate proposal.

See `AGENTS.md` for the development loop and `CONTRIBUTING.md` before you
open a pull request. Report security problems as `SECURITY.md` describes.
