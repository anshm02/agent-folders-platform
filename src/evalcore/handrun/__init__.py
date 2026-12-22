"""Hand runs: your own Claude Code sessions, stored when they used a registered folder.

`install` adds `hook.py` to your Claude Code settings. The hook reads the list that `registry` writes and puts
sessions in the inbox. `ingest` turns them into runs.
"""

import os
import tempfile
from pathlib import Path


def write_atomic(path: Path, content: bytes, mode: int = 0o600) -> None:
    """Whoever reads the file sees the old contents or the new, never half of them."""
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, temp = tempfile.mkstemp(dir=path.parent, prefix=".evalcore-")
    try:
        with open(handle, "wb") as file:
            file.write(content)
        os.chmod(temp, mode)
        os.replace(temp, path)
    except BaseException:
        os.unlink(temp)
        raise
