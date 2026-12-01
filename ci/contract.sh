#!/bin/sh
# Contract suite: codekit against the real Hermes execute_code RPC stub and server.
#
# PYTHON must import Hermes (the pinned image's python3 does; on a host, use the Python
# that runs Hermes). Hermes's bootstrap can re-exec the base interpreter, which drops a
# venv, so pytest goes into a --target directory on PYTHONPATH instead. pytest is pinned to
# the same version as the dev group in pyproject.toml.
set -eu
PYTHON="${PYTHON:-python3}"
DEPS="${CONTRACT_DEPS:-/tmp/codekit-contract-deps}"
if [ ! -d "$DEPS/pytest" ]; then
  "$PYTHON" -m venv "$DEPS.pip"
  "$DEPS.pip/bin/python" -m pip install --quiet --disable-pip-version-check \
    --target "$DEPS" 'pytest==9.2.0'
fi
export HERMES_AGENT_SRC="${HERMES_AGENT_SRC:-/opt/hermes}"
export PYTHONPATH="src:$DEPS"
out="${TMPDIR:-/tmp}/codekit-contract.out"
"$PYTHON" -m pytest -q -m contract -p no:cacheprovider tests/contract >"$out" 2>&1 || { cat "$out"; exit 1; }
cat "$out"
grep -Eq '[1-9][0-9]* passed' "$out"
if grep -Eq ' skipped' "$out"; then echo "contract suite skipped tests"; exit 1; fi
