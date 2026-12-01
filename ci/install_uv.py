"""Install the pinned uv release binary into /tmp/uv after checking its sha256.

Shared by every CI job that needs uv. Only the two known members of the
archive are written.
"""

import hashlib
import os
import tarfile
import urllib.request

UV_VERSION = "0.11.17"
UV_SHA256 = "0017ccecaeb4d431d7f93b583ebff0c5c38e00eb734fcf13d05f72ca419125fe"
DEST = "/tmp/uv"


def main() -> None:
    os.makedirs(DEST, exist_ok=True)
    url = f"https://github.com/astral-sh/uv/releases/download/{UV_VERSION}/uv-x86_64-unknown-linux-gnu.tar.gz"
    archive = os.path.join(DEST, "uv.tgz")
    urllib.request.urlretrieve(url, archive)
    with open(archive, "rb") as f:
        got = hashlib.sha256(f.read()).hexdigest()
    if got != UV_SHA256:
        raise SystemExit(f"uv tarball sha256 {got} != pinned {UV_SHA256}")
    with tarfile.open(archive) as t:
        for name in ("uv", "uvx"):
            src = t.extractfile(f"uv-x86_64-unknown-linux-gnu/{name}")
            assert src is not None
            with open(os.path.join(DEST, name), "wb") as dst:
                dst.write(src.read())
            os.chmod(os.path.join(DEST, name), 0o755)


if __name__ == "__main__":
    main()
