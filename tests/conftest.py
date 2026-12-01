from collections.abc import Iterator

import pytest

from codekit.backend import LocalBackend, set_backend


@pytest.fixture(autouse=True)
def _local_backend() -> Iterator[None]:
    """Unit tests run against the local backend; contract tests pin the Hermes one."""
    set_backend(LocalBackend())
    yield
    set_backend(None)
