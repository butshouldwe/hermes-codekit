import errno
import hashlib
import io
import os
import subprocess
import sys
from pathlib import Path

import pytest

from codekit.files import FileFacts, _stream_sha256, file_facts


def test_file_facts_for_binary_file(tmp_path: Path) -> None:
    path = tmp_path / "example.bin"
    payload = bytes(range(256)) * 4097
    path.write_bytes(payload)
    path.chmod(0o640)
    expected = FileFacts(sha256=hashlib.sha256(payload).hexdigest(), mode=0o640, size=len(payload))
    assert file_facts(path) == expected
    assert file_facts(str(path)) == expected


def test_file_facts_follows_symlink(tmp_path: Path) -> None:
    target = tmp_path / "empty.txt"
    target.touch()
    path = tmp_path / "link"
    path.symlink_to(target.name)
    facts = file_facts(path)
    assert facts == file_facts(target)
    assert facts.sha256 == hashlib.sha256(b"").hexdigest()
    assert facts.size == 0


def test_file_facts_digest_reads_in_bounded_chunks() -> None:
    class BoundedStream(io.BytesIO):
        def read(self, size: int | None = -1, /) -> bytes:
            assert size is not None and 0 < size <= 256 * 1024, "unbounded digest read"
            return super().read(size)

    payload = b"sample" * 100_000
    assert _stream_sha256(BoundedStream(payload)) == hashlib.sha256(payload).hexdigest()


def test_file_facts_preserves_missing_file_error(tmp_path: Path) -> None:
    missing = tmp_path / "missing"
    with pytest.raises(FileNotFoundError) as error:
        file_facts(missing)
    assert error.value.filename == str(missing)


def test_file_facts_rejects_directory(tmp_path: Path) -> None:
    with pytest.raises(IsADirectoryError):
        file_facts(tmp_path)


def test_file_facts_rejects_fifo_without_blocking(tmp_path: Path) -> None:
    fifo = tmp_path / "pipe"
    os.mkfifo(fifo)
    code = (
        "from codekit.files import file_facts\n"
        "import sys\n"
        "try: file_facts(sys.argv[1])\n"
        "except OSError as error: print(error.errno)\n"
        "else: sys.exit('unexpected success')\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", code, str(fifo)],
        capture_output=True,
        text=True,
        timeout=5,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == str(errno.EINVAL)
