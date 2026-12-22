"""Workspace templates: the files a run starts with, from `workspaces/<name>` next to the tested folder.

A template with a `build.py` is built once and kept under what went into it:

    <runs_root>/.templates/<key>/
      lock        held while building or checking
      building/   the copy that build.py runs in
      files/      the finished template
      hash        of files/, because the system may clean up old files in its temp folder
"""

import fcntl
import hashlib
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path

from evalcore import claude_cli, folders, workspace

SCRIPT = "build.py"
BUILD_TIMEOUT_S = 600
OUTPUT_TAIL = 4_000
POLL_S = 0.1
SAMPLES = Path(__file__).resolve().parents[2] / "samples"  # the product's own


def find(folder: dict, name: str) -> tuple[Path, str]:
    """Where the template is, and the hash of its contents."""
    workspace.check_plain_name(name)
    source = Path(folder["path"]).parent / "workspaces" / name
    if not source.is_dir():
        raise ValueError(f"No workspace {name!r}: {source} is missing")
    return source, folders.hash_folder(source)


def ready(
    source: Path,
    digest: str,
    *,
    runs_root: Path,
    env: dict[str, str],
    tool_env: Path | None,
    trusted_roots: list[Path],
    check_stop: Callable[[], None],
) -> Path:
    """The files to copy into the run folder. `check_stop` raises when the run is no longer wanted.

    A build script runs outside the sandbox, so only those under `trusted_roots` do.
    """
    if not (source / SCRIPT).is_file():
        return source
    for path in (source.resolve(), (source / SCRIPT).resolve()):
        if not any(_is_inside(path, root) for root in trusted_roots):
            reason = f"{path} is outside the trusted folders"
            raise ValueError(f"{SCRIPT} of the workspace {source.name!r} was not run: {reason}")

    recipe = [digest, str(tool_env), _packages(tool_env), sorted(env.items())]
    key = hashlib.sha256(json.dumps(recipe).encode()).hexdigest()
    home = runs_root / ".templates" / key
    home.mkdir(parents=True, exist_ok=True)
    with _locked(home / "lock", check_stop):
        if not _is_intact(home):
            _build(source, digest, home, env, tool_env, check_stop)
    return home / "files"


def _is_inside(path: Path, root: Path) -> bool:
    """By identity and not by name, because most Macs ignore letter case. `path` has its links resolved."""
    return root.exists() and any(parent.samefile(root) for parent in (path, *path.parents))


def _packages(tool_env: Path | None) -> list[str]:
    """What is installed, with versions: another database program may write other files."""
    found = tool_env.glob("lib/python*/site-packages/*.dist-info") if tool_env else []
    return sorted(path.relative_to(tool_env).as_posix() for path in found)


@contextmanager
def _locked(path: Path, check_stop: Callable[[], None]) -> Iterator[None]:
    """Between threads and processes. The system lets go when a process dies."""
    with open(path, "w") as lock:
        while True:
            check_stop()
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                time.sleep(POLL_S)
        yield


def _is_intact(home: Path) -> bool:
    files, digest = home / "files", home / "hash"
    return files.is_dir() and digest.is_file() and digest.read_text() == folders.hash_folder(files)


def _build(
    source: Path,
    digest: str,
    home: Path,
    env: dict[str, str],
    tool_env: Path | None,
    check_stop: Callable[[], None],
) -> None:
    building, files = home / "building", home / "files"
    claude_cli.kill_processes_in(building)  # a killed evalcore can leave a build behind
    for old in (building, files):
        if old.exists():
            shutil.rmtree(old)
    shutil.copytree(source, building, symlinks=True)
    if folders.hash_folder(building) != digest:
        raise RuntimeError(f"The workspace {source.name!r} was changed while it was copied")
    _run_script(building, env, tool_env, check_stop)
    (building / SCRIPT).unlink(missing_ok=True)
    (home / "hash").write_text(folders.hash_folder(building))
    building.rename(files)


def _run_script(
    building: Path, env: dict[str, str], tool_env: Path | None, check_stop: Callable[[], None]
) -> None:
    python = str(tool_env / "bin" / "python") if tool_env else sys.executable
    with tempfile.TemporaryDirectory(prefix="evalcore-build-") as tmp, tempfile.TemporaryFile() as output:
        process = subprocess.Popen(
            [python, SCRIPT], cwd=building, stdin=subprocess.DEVNULL, stdout=output, stderr=output,
            env=claude_cli.child_env(tmp, None, [str(Path(python).parent)], env), start_new_session=True,
        )  # fmt: skip
        deadline = time.monotonic() + BUILD_TIMEOUT_S
        try:
            while process.poll() is None:
                check_stop()
                if time.monotonic() > deadline:
                    raise TimeoutError(f"{SCRIPT} did not finish within {BUILD_TIMEOUT_S} s")
                time.sleep(POLL_S)
        finally:
            _stop(process, building)
        if process.returncode != 0:
            output.seek(max(0, output.seek(0, os.SEEK_END) - OUTPUT_TAIL))
            text = output.read().decode(errors="replace").strip()
            raise RuntimeError(f"{SCRIPT} failed with exit code {process.returncode}: {text}")


def _stop(process: subprocess.Popen, building: Path) -> None:
    """Stop the script and whatever it started, so nothing changes the template later."""
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass  # everything in the group has ended
    process.wait()
    claude_cli.kill_processes_in(building)
