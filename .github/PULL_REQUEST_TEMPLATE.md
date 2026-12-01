## What and why

<!-- Two to four sentences: what changed, and what a reviewer should focus on. -->

## Evidence

<!-- For a bug fix: the test that failed on the old code, and that you saw it fail. -->

- [ ] `uv run ruff check . && uv run ruff format --check .`
- [ ] `uv run mypy`
- [ ] `uv run pytest` and `uv run pytest bench`
- [ ] Contract suite (`ci/contract.sh`) if a backend or the Hermes tool contract changed
- [ ] No new runtime dependency in the core
