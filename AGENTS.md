# hermes-codekit: agent guide

## What this repo is

A zero-dependency Python library of typed helpers for Hermes `execute_code`
cells. The helper set is chosen from telemetry: 18,354 `execute_code` calls
across 943 sessions (2026-10-31 to 2026-11-30), ranked by distinct sessions.

## Rules

1. **Guarded by default.** In a Hermes cell, commands run through the
   `terminal` tool and writes go through `write_file`, never `subprocess` or a
   direct `open(..., "w")`. The local backend is explicit opt-in.
2. **No runtime dependencies.** The kernel interpreter has no third-party
   packages; a `yaml` import failed 36 times in the mined corpus.
3. **Contract tests use the real Hermes RPC.** `tests/contract/` imports the
   Hermes stub generator and RPC server from `HERMES_AGENT_SRC`. Mocks alone do
   not count as proof of the tool contract.
4. **Benchmarks only for pure CPU paths** declared in `bench/hot-paths.json`,
   each with provenance. Tool and network calls get contract tests, not
   wall-clock benchmarks.
5. **Typed public API.** `mypy --strict` passes on `src`, `tests` and `bench`.

## Development loop

```bash
uv sync --locked
uv run ruff check . && uv run ruff format --check .
uv run mypy
uv run pytest                      # unit suite (contract tests are deselected by default)
uv run pytest bench                # benchmark smoke run + negative controls
uv run pytest bench --codspeed     # local wall-clock measurement (advisory)

# Contract suite: needs a Python that imports Hermes. CI uses the pinned image.
PYTHON=/path/to/hermes/python HERMES_AGENT_SRC=~/.hermes/hermes-agent sh ci/contract.sh
```

Benchmarks: add one only for a surface declared in `bench/hot-paths.json`, with
provenance. `tests/test_bench_manifest.py` fails when the two disagree.
Do not commit a baseline measured on a developer machine.

Lockfile: commit `uv.lock`; installs never rewrite it (`uv sync --locked`).

## Delivery

GitHub `butshouldwe/hermes-codekit`. Changes land on `main` through pull
requests that a maintainer reviews and merges. Work on a branch from the
current `main`; `CONTRIBUTING.md` has the rules for evidence.
