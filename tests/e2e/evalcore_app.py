"""The real `evalcore serve` with its worker, as a process of its own, on data in a temporary folder.

Tests prepare the data before the server starts. After that they only use the pages.
"""

import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
from pathlib import Path

from fake_programs import shell_program
from sample_folder import json_lines, wait_for
from samples_kit import SAMPLES, folder_of, setup_of

from evalcore import cases, folders
from evalcore.handrun import registry
from evalcore.store import Store

HERE = Path(__file__).resolve().parent
EVALCORE = Path(sys.executable).with_name("evalcore")
SOON_S = 20


class App:
    def __init__(self, root: Path, data_of: "App | None" = None):
        """`data_of`: start with a copy of what a closed app has stored. Both know the same folders."""
        self.root = root
        for name in ("home", "scratch", "claude"):
            (root / name).mkdir(parents=True)
        if data_of:
            shutil.copytree(data_of.data, root / "data")
        self.data, self.samples = root / "data", data_of.samples if data_of else root / "samples"
        self.store = Store(self.data)
        self.process, self.port, self.extra_env = None, 0, {}
        self.pages = ["--workbench"]  # or none, for the app that people use
        self.cast_path = root / "claude" / "cast.json"
        python, player = shlex.quote(sys.executable), shlex.quote(str(HERE / "acting_claude.py"))
        self.claude = shell_program(root / "claude" / "claude", (
            'export FAKE_CAST="${0%/*}/cast.json"\n'
            f'exec {python} -B {player} "$@"\n'
        ))  # fmt: skip
        self.claude_plays({"agents": [], "judges": {}})

    # --- before it starts

    def claude_plays(self, cast):
        self.cast_path.write_text(json.dumps(cast))
        Path(f"{self.cast_path}.played.json").unlink(missing_ok=True)

    def add_folder(self, sample, approved=None, with_tests=True):
        """A copy of a sample folder with its tests. `approved` names those that can run, or is None for all."""
        copy = self.samples / sample
        shutil.copytree(
            SAMPLES / sample, copy, ignore=shutil.ignore_patterns("folder", "cases", "target", "logs", "*.duckdb*")
        )
        shutil.copytree(folder_of(sample), copy / "folder")
        config = setup_of(sample)
        folders.register(self.store, copy / "folder", folder_id=sample, title=config["title"], config=config)
        found = SAMPLES / sample / "cases" if with_tests else copy / "no tests"
        for case in cases.import_dir(self.store, sample, found, SAMPLES / sample):
            if approved is None or case["slug"] in approved:
                cases.approve(self.store, case["id"], "The builder", case["version"])
        registry.write(self.store)
        return copy / "folder"

    # --- the server

    @property
    def env(self):
        """Nothing of the person who runs the tests: not their home, and no key."""
        return {
            "HOME": str(self.root / "home"), "PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "LANG": "en_US.UTF-8",
            "TMPDIR": str(self.root / "scratch"), "PYTHONDONTWRITEBYTECODE": "1",
            "EVALCORE_DATA": str(self.data), "EVALCORE_CLAUDE_BIN": str(self.claude), **self.extra_env,
        }  # fmt: skip

    @property
    def address(self):
        return f"http://127.0.0.1:{self.port}"

    @property
    def said(self):
        return (self.root / "serve.out").read_text() + (self.root / "serve.err").read_text()

    def start(self):
        """On a free port, and on the same one again after `close`."""
        with open(self.root / "serve.out", "wb") as out, open(self.root / "serve.err", "wb") as err:
            self.process = subprocess.Popen(
                [EVALCORE, "serve", "--no-open", "--port", str(self.port), *self.pages], env=self.env, cwd=self.root / "home",
                stdin=subprocess.DEVNULL, stdout=out, stderr=err, start_new_session=True,
            )  # fmt: skip

        def address():
            assert self.process.poll() is None, f"evalcore serve ended: {self.said}"
            return re.search(r"http://127\.0\.0\.1:(\d+)", self.said)

        self.port = int(wait_for(address, "evalcore says its address", SOON_S)[1])
        return self

    def close(self, how=signal.SIGINT):
        """As Ctrl-C does. It must stop by itself and take its agents with it."""
        self.process.send_signal(how)
        self.process.wait(SOON_S)
        assert "Traceback" not in self.said, self.said

    def clean_up(self):
        if self.process and self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(SOON_S)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait()
        for call in self.calls:  # only if the server was killed: otherwise it has stopped them
            if str(HERE) in command_of(call["pid"]):
                os.kill(call["pid"], signal.SIGKILL)

    @property
    def calls(self):
        """What the fake `claude` was asked, in order."""
        return json_lines(self.root / "claude" / "calls.jsonl")

    @property
    def agents(self):
        return [call for call in self.calls if call["is_agent"]]


def command_of(pid):
    return subprocess.run(["/bin/ps", "-o", "command=", "-p", str(pid)], capture_output=True, text=True).stdout
