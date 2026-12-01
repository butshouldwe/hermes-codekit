"""Run codekit against the real Hermes execute_code RPC stub and server.

``HERMES_AGENT_SRC`` names a Hermes source tree (``/opt/hermes`` in the pinned image). The
suite starts the real ``_rpc_server_loop`` with the default dispatcher
(``handle_function_call``, so ``pre_tool_call`` hooks run), generates the real
``hermes_tools`` stub, and points ``HermesBackend`` at it. A missing or wrong path fails
the run: a contract suite that skips proves nothing.
"""

from __future__ import annotations

import importlib
import importlib.util
import os
import socket
import sys
import tempfile
import threading
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from types import ModuleType
from typing import Any, cast

import pytest

from codekit.backend import HermesBackend, HermesTools, set_backend

_HOME = tempfile.mkdtemp(prefix="codekit-contract-home-")


def _hermes_src() -> Path:
    raw = os.environ.get("HERMES_AGENT_SRC", "")
    if not raw:
        raise pytest.UsageError("contract tests need HERMES_AGENT_SRC (a Hermes source tree)")
    src = Path(raw).expanduser().resolve()
    if not (src / "tools" / "code_execution_tool.py").is_file():
        raise pytest.UsageError(f"HERMES_AGENT_SRC={src} has no tools/code_execution_tool.py")
    return src


def pytest_configure(config: pytest.Config) -> None:
    markexpr = config.getoption("markexpr") or ""
    if "contract" not in markexpr or "not contract" in markexpr:
        return
    # A throwaway HERMES_HOME before any Hermes import: tools read it at import time.
    os.environ["HERMES_HOME"] = _HOME
    sys.path.insert(0, str(_hermes_src()))
    if importlib.util.find_spec("hermes_bootstrap") is not None:
        importlib.import_module("hermes_bootstrap")


@dataclass
class Rpc:
    tools: ModuleType
    log: list[dict[str, Any]]
    workdir: Path
    hooks: list[Callable[..., Any]] = field(default_factory=list)

    @property
    def backend(self) -> HermesBackend:
        return HermesBackend(cast(HermesTools, self.tools))


@pytest.fixture
def rpc_factory(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Callable[..., Rpc]]:
    code_tool = importlib.import_module("tools.code_execution_tool")
    rpc_mod = importlib.import_module("tools.code_execution_rpc")
    plugins = importlib.import_module("hermes_cli.plugins")
    stops: list[threading.Event] = []
    added: list[tuple[str, Callable[..., Any]]] = []
    manager = plugins.get_plugin_manager()
    # The pinned image sets HERMES_WRITE_SAFE_ROOT=/opt/data; tests that need it set it.
    monkeypatch.delenv("HERMES_WRITE_SAFE_ROOT", raising=False)

    def make(max_tool_calls: int = 50) -> Rpc:
        # AF_UNIX paths cap at 108 bytes; pytest's tmp_path is often longer.
        sock_dir = tempfile.mkdtemp(prefix="ck", dir="/tmp")
        sock_path = os.path.join(sock_dir, f"rpc{len(stops)}.sock")
        server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        server.bind(sock_path)
        server.listen(1)
        stop = threading.Event()
        stops.append(stop)
        log: list[dict[str, Any]] = []
        token = f"contract-token-{len(stops)}"
        thread = threading.Thread(
            target=rpc_mod._rpc_server_loop,
            args=(
                server,
                "codekit-contract",
                log,
                [0],
                max_tool_calls,
                code_tool.SANDBOX_ALLOWED_TOOLS,
                stop,
                token,
            ),
            daemon=True,
        )
        thread.start()
        stub = tmp_path / f"hermes_tools_{len(stops)}.py"
        stub.write_text(
            code_tool.generate_hermes_tools_module(sorted(code_tool.SANDBOX_ALLOWED_TOOLS))
        )
        monkeypatch.setenv("HERMES_RPC_SOCKET", sock_path)
        monkeypatch.setenv("HERMES_RPC_TOKEN", token)
        spec = importlib.util.spec_from_file_location(f"hermes_tools_{len(stops)}", stub)
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        rpc = Rpc(module, log, tmp_path)
        set_backend(rpc.backend)
        return rpc

    def add_hook(fn: Callable[..., Any], name: str = "pre_tool_call") -> None:
        manager._hooks.setdefault(name, []).append(fn)
        added.append((name, fn))

    make.add_hook = add_hook  # type: ignore[attr-defined]
    yield make
    for name, fn in added:
        manager._hooks[name].remove(fn)
    for stop in stops:
        stop.set()
    set_backend(None)


@pytest.fixture
def rpc(rpc_factory: Callable[..., Rpc]) -> Rpc:
    return rpc_factory()
