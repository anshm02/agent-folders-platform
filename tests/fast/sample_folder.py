"""A small made-up folder with a fake tool server, for the runner and queue tests.

The folder's `env` reaches the agent, so that is how the fake `claude` learns where its script and log are.
"""

import importlib
import json
import sys
import time
from pathlib import Path

import pytest

from evalcore import cases, folders
from evalcore.store import Store

FAKE = Path(__file__).resolve().parents[1] / "fixtures" / "fake_claude.py"
MODEL = "claude-haiku-5-5"
SKILL = "---\nname: gl-recon\ndescription: Reconcile the ledger.\n---\nFollow the house rules.\n"

# Notes what the agent can see at the moment it starts, then becomes the fake `claude`.
PROBE = f"""#!{sys.executable}
import json, os, sys
from pathlib import Path

def files(folder):
    return {{p.relative_to(folder).as_posix(): p.read_text() for p in Path(folder).rglob("*") if p.is_file()}}

argv = sys.argv
plugin = argv[argv.index("--plugin-dir") + 1]
seen = {{
    "cwd": os.getcwd(), "work": files("."), "plugin_dir": plugin, "plugin": files(plugin),
    "settings": json.loads(Path(argv[argv.index("--settings") + 1]).read_text()),
}}
with open(os.environ["PROBE_LOG"], "a") as log:
    log.write(json.dumps(seen) + "\\n")
os.execv(sys.executable, [sys.executable, {str(FAKE)!r}, *argv[1:]])
"""


def load(name):
    try:
        return importlib.import_module(name)
    except ModuleNotFoundError as error:
        pytest.fail(f"not built yet: {error}")


def write(path, content):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content)
    return path


def executable(path, content):
    write(path, content).chmod(0o755)
    return path


def wait_for(condition, what, seconds=10):
    """Real time: for threads and processes, never for a back-off."""
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if found := condition():
            return found
        time.sleep(0.01)
    pytest.fail(f"still waiting after {seconds} s: {what}")


def json_lines(path):
    return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


def case_doc(slug="november", **changes):
    return {
        "id": slug,
        "title": "Reconcile November",
        "prompt": f"Reconcile {slug}.\nWrite report.md.",
        "tools": {"internal-gl": {"tables": {"balances": [{"account": "1000", "amount": 4321.17}]}}},
        "expected": "One balance, 4321.17.",
        "criteria": [
            {"id": "used", "text": "Uses the skill", "kind": "rule",
             "rule": {"type": "skill_used", "any_of": ["gl-recon"]}},
        ],
        **changes,
    }  # fmt: skip


class Sample:
    def __init__(self, root: Path):
        self.root = root
        self.store = Store(root / "data")
        self.runs_root = root / "agent-evals"
        self.script_path = root / "fake" / "script.json"
        self.log = root / "fake" / "calls.jsonl"
        self.probe_log = root / "fake" / "probe.jsonl"
        self.probe = executable(root / "fake" / "probe", PROBE)
        self.script({"result": "ok"})

        self.source = root / "sample" / "folder"
        write(self.source / ".claude-plugin" / "plugin.json", json.dumps({"name": "gl", "version": "0.1.0"}))
        write(self.source / "skills" / "gl-recon" / "SKILL.md", SKILL)
        write(self.source / "assets" / "policy.txt", "Tolerance: 0.50\n")
        self.workspaces = root / "sample" / "workspaces"  # next to the folder, as in samples/<id>/
        self.folder = self.register(self.source, "gl-reconciler")

    def register(self, path, folder_id):
        config = {
            "tools": {
                "internal-gl": {
                    "get_balances": {
                        "description": "Read balances",
                        "input": {"type": "object", "properties": {"account": {"type": "string"}}},
                        "answer": {"table": "balances", "where": {"account": "account"}},
                    },
                    "post_journal": {
                        "description": "Post an entry",
                        "input": {"type": "object", "properties": {}},
                        "writes": True,
                    },
                },
            },
            "env": {
                "FAKE_CLAUDE_SCRIPT": str(self.script_path),
                "FAKE_CLAUDE_LOG": str(self.log),
                "PROBE_LOG": str(self.probe_log),
                "LEDGER_REGION": "emea",
            },
        }
        # The title differs from the plugin's name, which is what Claude calls its skills by.
        return folders.register(self.store, path, folder_id=folder_id, title="Reconcile the ledger", config=config)

    def version(self, folder_id="gl-reconciler"):
        """The newest version."""
        return self.store.one(
            "SELECT * FROM folder_versions WHERE folder_id = ? ORDER BY number DESC LIMIT 1", (folder_id,)
        )

    def version_dir(self):
        return self.store.path("versions", self.version()["hash"])

    def script(self, *rules):
        """What the fake `claude` answers. See tests/fixtures/fake_claude.py."""
        write(self.script_path, json.dumps(rules))

    def calls(self):
        return json_lines(self.log)

    def seen(self):
        return json_lines(self.probe_log)

    def add_case(self, slug, *, approved=True, folder_id="gl-reconciler", **changes):
        case = cases.save(self.store, folder_id, case_doc(slug, **changes), source="hand")
        if approved:
            cases.approve(self.store, case["id"], "Ansh", case["version"])
        return case["id"]


@pytest.fixture
def sample(tmp_path, monkeypatch):
    monkeypatch.setenv("EVALCORE_CLAUDE_BIN", str(FAKE))
    return Sample(tmp_path)
