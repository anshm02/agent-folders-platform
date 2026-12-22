"""`evalcore serve`: the pages and the worker in one process. It runs for real, without a browser
(`--no-open`), a free port (`--port 0`), the test's own data folder and the fake `claude`.
"""

import json
import os
import re
import signal
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

import pytest
from fake_programs import FAKE_CLAUDE
from grading_kit import CAUSE, EXPLAINS, REPORT, USED, FakeGrader, asked_for, says
from sample_folder import MODEL, wait_for

import evalcore
from evalcore import jobs

CODE = "import sys; from evalcore.cli import main; sys.exit(main())"
SOON_S = 20


class Server:
    def __init__(self, sample, port, claude):
        home, scratch = sample.root / "home", sample.root / "scratch"
        for folder in (home, scratch):
            folder.mkdir(exist_ok=True)
        self.sample, self.claude = sample, claude
        self.out, self.err = sample.root / "serve.out", sample.root / "serve.err"
        env = {
            "HOME": str(home), "PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "TMPDIR": str(scratch),
            "PYTHONPATH": str(Path(evalcore.__file__).parents[1]), "PYTHONDONTWRITEBYTECODE": "1",
            "EVALCORE_DATA": str(sample.store.dir),
            "EVALCORE_CLAUDE_BIN": str(claude.binary if claude else FAKE_CLAUDE),
        }  # fmt: skip
        with open(self.out, "wb") as out, open(self.err, "wb") as err:
            self.process = subprocess.Popen(
                [sys.executable, "-c", CODE, "serve", "--no-open", "--port", str(port)],
                env=env, cwd=home, stdin=subprocess.DEVNULL, stdout=out, stderr=err, start_new_session=True,
            )  # fmt: skip

    @property
    def said(self):
        return self.out.read_text()

    @property
    def port(self):
        """Once the pages can be opened."""

        def ready():
            assert self.process.poll() is None, f"it ended: {self.said}{self.err.read_text()}"
            return re.search(r"http://127\.0\.0\.1:(\d+)", self.said)

        port = int(wait_for(ready, "the address in the output", SOON_S)[1])
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=SOON_S) as page:
            assert page.status == 200
        return port

    def end(self, how):
        self.process.send_signal(how)
        self.process.wait(SOON_S)

    def clean_up(self):
        """Only what this test started."""
        if self.process.poll() is None:
            self.process.terminate()  # it stops its agents, also one that isn't in the log yet
            try:
                self.process.wait(5)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait()
        for call in self.claude.calls if self.claude else self.sample.calls():
            if is_alive(call["pid"]) and "fake_claude" in command_of(call["pid"]):
                os.kill(call["pid"], signal.SIGKILL)


def is_alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def command_of(pid):
    return subprocess.run(["/bin/ps", "-o", "command=", "-p", str(pid)], capture_output=True, text=True).stdout


@pytest.fixture
def serve(sample):
    servers = []

    def start(port=0, claude=None):
        """`claude`: a FakeGrader that also plays the agent. Without it, the grader's questions have no script."""
        servers.append(Server(sample, port, claude))
        return servers[-1]

    yield start
    for server in servers:
        server.clean_up()


def queue(sample, tries, **changes):
    case_id = sample.add_case("november", **changes)
    return jobs.start_batch(sample.store, "gl-reconciler", sample.version()["id"], [case_id], [MODEL], tries, "all")


def test_it_listens_on_this_computer_only(serve):
    server = serve()
    port = server.port

    listed = subprocess.run(
        ["/usr/sbin/lsof", "-nP", "-a", "-p", str(server.process.pid), "-iTCP", "-sTCP:LISTEN", "-Fn"],
        capture_output=True, text=True,
    ).stdout  # fmt: skip

    assert [line[1:] for line in listed.splitlines() if line.startswith("n")] == [f"127.0.0.1:{port}"]


def test_a_taken_port_is_said_plainly(serve):
    with socket.socket() as other:
        other.bind(("127.0.0.1", 0))
        other.listen()
        port = other.getsockname()[1]

        server = serve(port)
        code = server.process.wait(SOON_S)

    problem = server.err.read_text()
    assert code == 1
    assert str(port) in problem and re.search(r"taken|in use|used", problem)
    assert "Traceback" not in problem and len(problem.strip().splitlines()) == 1
    assert "http://" not in server.said


@pytest.mark.parametrize("how", [signal.SIGINT, signal.SIGTERM, signal.SIGHUP], ids=lambda how: how.name)
def test_ending_it_stops_the_agents_and_frees_the_port(serve, sample, how):
    sample.script({"result": "too late", "sleep_s": 120})
    batch = queue(sample, 2)
    server = serve()
    port = server.port
    agents = wait_for(lambda: len(sample.calls()) == 2 and sample.calls(), "both agents run", SOON_S)
    assert all(is_alive(agent["pid"]) for agent in agents)

    server.end(how)

    assert not [agent["pid"] for agent in agents if is_alive(agent["pid"])], "an agent goes on without the server"
    with socket.socket() as next_one:
        next_one.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        next_one.bind(("127.0.0.1", port))
    runs = sample.store.all("SELECT status, owner FROM runs WHERE rowid IN (SELECT max(rowid) FROM runs "
                            "WHERE batch_id = ? GROUP BY try_no)", (batch,))  # fmt: skip
    assert runs == [{"status": "queued", "owner": None}] * 2, "the worker wasn't stopped in order"
    assert "Traceback" not in server.err.read_text()


@pytest.mark.parametrize("tries, words", [(1, r"\b1 try is waiting and will be run\b"),
                                          (3, r"\b3 tries are waiting and will be run\b")])  # fmt: skip
def test_what_is_queued_at_the_start_is_named(serve, sample, tries, words):
    """It uses the subscription, so nobody should be surprised by it."""
    sample.script({"result": "ok", "sleep_s": 120})
    queue(sample, tries)

    server = serve()
    server.port

    wait_for(lambda: re.search(words, server.said), f"{words!r} in {server.said!r}", 5)


def test_what_waits_for_a_usage_limit_is_not_said_to_start_now(serve, sample):
    sample.script({"result": "ok"})
    queue(sample, 3)
    sample.store.execute("UPDATE rate_limit SET until = ?", (time.time() + 3600,))

    server = serve()
    server.port

    wait_for(lambda: "3 tries are waiting and will be run" in server.said, f"the tries in {server.said!r}", 5)
    assert not re.search(r"\bnow\b", server.said)
    assert sample.calls() == []


def test_an_empty_queue_is_not_mentioned(serve, sample):
    server = serve()
    server.port
    server.end(signal.SIGTERM)

    assert "waiting" not in server.said
    assert json.dumps(sample.calls()) == "[]"


@pytest.mark.parametrize("how", [signal.SIGINT, signal.SIGTERM, signal.SIGHUP], ids=lambda how: how.name)
def test_ending_it_stops_the_grader_and_the_next_start_grades(serve, sample, how):
    """The agent has finished, so only the grade is still to be made."""
    claude = FakeGrader(sample.root / "fake claude")
    claude.answers(
        says("cause", "passed", sleep_s=120, times=1), says("cause", "passed"), EXPLAINS,
        {"result": "Done.", "files": {"report.md": REPORT}},
    )  # fmt: skip
    batch = queue(sample, 1, criteria=[{**one, "stage": None} for one in (USED, CAUSE)])
    question = asked_for("cause")["when"]["prompt_contains"]

    def asked():
        return [call for call in claude.calls if question in call["prompt"]]

    def run():
        columns = "status, owner, graded_at, gradings_lost, error"
        [found] = sample.store.all(f"SELECT {columns} FROM runs WHERE batch_id = ?", (batch,))
        return found

    server = serve(claude=claude)
    server.port
    [grader] = wait_for(asked, "the grader is asked", SOON_S)
    assert is_alive(grader["pid"])

    server.process.send_signal(how)

    wait_for(lambda: not is_alive(grader["pid"]), "the grader is stopped", 8)
    server.process.wait(8)
    assert len(claude.calls) == 2, "Claude was asked again while stopping"
    assert sample.store.all("SELECT * FROM grades") == []
    assert run() == {"status": "done", "owner": None, "graded_at": None, "gradings_lost": 0, "error": None}
    assert "Traceback" not in server.err.read_text()

    serve(claude=claude).port

    wait_for(lambda: run()["graded_at"], "the run is graded", SOON_S)
    grades = sample.store.all("SELECT criterion_id, verdict FROM grades WHERE is_current")
    assert {"criterion_id": "cause", "verdict": "passed"} in grades and len(grades) == 2
    assert run()["error"] is None
    agents = [call for call in claude.calls if "<criterion" not in call["prompt"] and "<failed" not in call["prompt"]]
    assert len(agents) == 1, "the agent ran again"
