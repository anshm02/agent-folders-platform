"""The final workspace of a run, stored as an archive: what is in it, and running a program in a fresh copy of it.

The program may be, or may run, something an agent wrote. So it gets a copy that is thrown away, a sandbox without
network that opens only that copy and the tool environment, and an environment built from nothing. Afterwards
everything it started is stopped.
"""

import hashlib
import os
import posixpath
import re
import subprocess
import tarfile
import tempfile
from contextlib import contextmanager
from pathlib import Path

from evalcore import claude_cli
from evalcore.bundle import CannotCheck

MAX_OUTPUT_BYTES = 5_000_000
MAX_FILE_BLOCKS = 4_194_304  # of 512 bytes: 2 GB for each file that a command writes
TOOL_ENV = Path(__file__).resolve().parents[2] / ".eval-env"  # or EVALCORE_TOOL_ENV
LINK = "a link"


@contextmanager
def open_archive(archive: Path, max_bytes: int):
    """The stored workspace. Whatever goes wrong with it, there or in the caller's block, can't be checked."""
    try:
        with tarfile.open(archive) as tar:
            if sum(member.size for member in tar) > max_bytes:
                raise CannotCheck(f"The stored workspace is bigger than {max_bytes:,} bytes.")
            yield tar
    except (tarfile.TarError, OSError, KeyError) as error:
        raise CannotCheck(f"The stored workspace can't be read safely: {error}") from error


def file_hashes(archive: Path, max_bytes: int) -> dict[str, str]:
    """Path to SHA-256, or LINK for a link, which isn't followed."""
    files = {}
    with open_archive(archive, max_bytes) as tar:
        for member in tar:
            name = posixpath.normpath(member.name)
            if member.isreg() or member.islnk():  # islnk: a second name of a file in the archive
                files[name] = hashlib.file_digest(tar.extractfile(member), "sha256").hexdigest()
            elif not member.isdir():
                files[name] = LINK
    return files


# --- Running a program


# Only what is listed can be read or written. There is no network and no contact with other programs, not even with
# the keychain. kern.proc* is closed because it shows the environment of other processes.
SANDBOX = """
(version 1)
(deny default)
(import "dyld-support.sb")
(allow process-fork process-exec)
(allow signal (target same-sandbox))
(allow ipc-posix-sem)
(allow sysctl-read)
(deny sysctl-read (sysctl-name-prefix "kern.proc"))
(allow file-read-metadata
  (literal "/etc") (literal "/tmp") (literal "/var")
  (path-ancestors (param "COPY")) (path-ancestors (param "TOOLS")) (path-ancestors (param "PYTHON")))
(allow file-read*
  (literal "/") (subpath "/usr") (subpath "/bin") (subpath "/sbin") (subpath "/System")
  (subpath "/opt/homebrew/opt") (subpath "/opt/homebrew/Cellar") (subpath "/private/var/db/timezone")
  (literal "/private/etc/localtime")
  (literal "/dev/null") (literal "/dev/zero") (literal "/dev/random") (literal "/dev/urandom")
  (subpath (param "COPY")) (subpath (param "TEMP")) (subpath (param "TOOLS")) (subpath (param "PYTHON")))
(allow file-write* (subpath (param "COPY")) (subpath (param "TEMP")))
(allow file-write-data (literal "/dev/null"))
"""


def run_in_copy(archive: Path, argv: list[str], *, timeout_s: float, max_bytes: int) -> tuple[int, str]:
    """Run a program in a fresh copy of the workspace. Returns its exit code and the end of its output."""
    if not archive.is_file():
        raise CannotCheck("The run has no stored workspace, so nothing can be run in it.")
    with (
        tempfile.TemporaryDirectory(prefix="evalcore-check-", ignore_cleanup_errors=True) as root,
        tempfile.TemporaryFile() as output,
    ):
        folder = Path(root).resolve()  # the sandbox compares real paths
        copy, temp = folder / "work", folder / "tmp"
        copy.mkdir()
        temp.mkdir()
        with open_archive(archive, max_bytes) as tar:
            tar.extractall(copy, filter="data")  # refuses everything that would land or point outside
        params, env = sandbox_setup(copy, temp)
        limited = ["/bin/sh", "-c", f'ulimit -f {MAX_FILE_BLOCKS}; exec "$@"', "sh"]
        process = subprocess.Popen(
            [*limited, "/usr/bin/sandbox-exec", "-p", SANDBOX, *params, *argv],
            cwd=copy, env=env, stdin=subprocess.DEVNULL, stdout=output, stderr=subprocess.STDOUT,
            start_new_session=True,
        )  # fmt: skip
        try:
            finished = claude_cli.wait_and_stop(process, timeout_s)
        finally:
            claude_cli.kill_processes_in(folder)
        if not finished:
            raise CannotCheck(f"Stopped, because it took longer than {timeout_s} seconds.")
        output.seek(max(0, output.seek(0, os.SEEK_END) - MAX_OUTPUT_BYTES))
        shown = output.read().decode(errors="replace").replace("\0", "")
    return process.returncode, re.sub(r"\x1b\[[\d;]*[A-Za-z]", "", shown)  # without colours


def sandbox_setup(copy: Path, temp: Path) -> tuple[list[str], dict[str, str]]:
    """The sandbox's parameters, and the whole environment of the program."""
    tools = Path(os.environ.get("EVALCORE_TOOL_ENV") or TOOL_ENV).resolve()
    python = (tools / "bin" / "python").resolve()
    if not python.is_file():
        raise CannotCheck(f"The tool environment {tools} has no Python, so nothing can be run.")
    interpreter = python.parent.parent
    for folder in (tools, interpreter):
        if Path.home().resolve().is_relative_to(folder):
            raise CannotCheck(f"The tool environment would open the home folder to the command: {folder}")
    folders = {"COPY": copy, "TEMP": temp, "TOOLS": tools, "PYTHON": interpreter}
    env = {
        "HOME": str(temp),
        "TMPDIR": str(temp),
        "TMPPREFIX": f"{temp}/zsh",  # zsh writes here-documents there, and not in TMPDIR
        "PATH": f"{tools}/bin:/usr/bin:/bin:/usr/sbin:/sbin",
        "SHELL": "/bin/zsh",
        "LANG": "en_US.UTF-8",
        "DBT_SEND_ANONYMOUS_USAGE_STATS": "false",
    }
    return [part for name, path in folders.items() for part in ("-D", f"{name}={path}")], env
