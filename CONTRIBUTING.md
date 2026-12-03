# Contributing

Pull requests go to `main` on GitHub. A maintainer reviews and merges them;
authorship is kept.

Everyone taking part follows the
[code of conduct](.github/CODE_OF_CONDUCT.md). Use the issue forms for bugs,
requests and questions; report a security problem privately, as
[SECURITY.md](SECURITY.md) describes.

## Before you open a pull request

Run the same checks as CI:

```bash
uv sync --locked
uv run ruff check . && uv run ruff format --check .
uv run mypy
uv run pytest
uv run pytest bench
```

If you change a backend or the Hermes tool contract, also run the contract
suite against a real Hermes checkout (`ci/contract.sh`, see `AGENTS.md`).

## Rules for evidence

- A bug fix comes with a test that fails on the old code. Say in the pull
  request that you saw it fail.
- A number in the README or a docstring names its source. A performance
  claim names the recorded run it comes from.
- A new benchmark needs an entry in `bench/hot-paths.json` with its
  provenance. Tool and network calls get contract tests, not benchmarks.
- A proposal for a new helper cites counts from `python -m codekit.survey`
  where it can.
- Keep the core free of runtime dependencies.
- A change under `src/` raises `__version__` in `src/codekit/__init__.py`:
  the patch number for a fix, the minor number for a new helper. CI checks
  it (`ci/check_version.py`), because pip will not replace an installed copy
  that has the same version.
