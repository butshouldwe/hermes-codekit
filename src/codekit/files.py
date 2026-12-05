"""Read-only inspection of local files."""

from __future__ import annotations

import errno
import hashlib
import os
import stat
from dataclasses import dataclass
from typing import BinaryIO


@dataclass(frozen=True)
class FileFacts:
    """Raw SHA-256 hex digest, permission bits, and byte size."""

    sha256: str
    mode: int
    size: int


def _stream_sha256(stream: BinaryIO) -> str:
    digest = hashlib.sha256()
    while chunk := stream.read(256 * 1024):
        digest.update(chunk)
    return digest.hexdigest()


def _nonblocking_open(path: str, flags: int) -> int:
    return os.open(path, flags | os.O_NONBLOCK)


def file_facts(path: str | os.PathLike[str]) -> FileFacts:
    """Read a regular file's raw SHA-256, permission bits, and size in bytes.

    On POSIX, this follows symlinks and uses one open file for metadata and
    digest. The digest reads in bounded chunks. This does not give an atomic
    snapshot if another process changes the contents in place. Missing paths,
    non-regular files, and other filesystem failures raise ``OSError``.
    """
    with open(path, "rb", opener=_nonblocking_open) as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode):
            raise OSError(errno.EINVAL, "expected a regular file", os.fspath(path))
        return FileFacts(_stream_sha256(stream), stat.S_IMODE(info.st_mode), info.st_size)
