"""One try: what the agent gets, what comes back, what is kept, and what is left when something fails."""

import hashlib
import json
import subprocess
import sys
import tarfile
import threading
from pathlib import Path

import pytest
from sample_folder import MODEL, SKILL, case_doc, executable, load, write

from evalcore import folders, trace, workspace

RECORDINGS = Path(__file__).resolve().parents[1] / "fixtures" / "recordings"
RESETS_AT = 1797934800
KEPT = {"raw.jsonl", "tool_calls.jsonl", "before.json", "after", "workspace.tar", "meta.json"}
READ_BALANCE = {"server": "internal-gl", "tool": "get_balances", "arguments": {"account": "1000"}}


@pytest.fixture
def runner():
    return load("evalcore.runner")


class Tries:
    """Runs one case after another through one ClaudeCodeRunner."""

    def __init__(self, module, sample, **options):
        self.module, self.sample = module, sample
        self.agent = module.ClaudeCodeRunner(runs_root=sample.runs_root, **options)

    def dest(self, run_id="run-1"):
        return self.sample.store.path("runs", run_id)

    def __call__(self, run_id="run-1", *, files=None, folder=None, version_dir=None, **doc):
        return self.agent.run(
            self.module.RunRequest(
                run_id=run_id,
                case_doc=case_doc(**doc),
                folder=folder or self.sample.folder,
                version_dir=version_dir or self.sample.version_dir(),
                model=MODEL,
                dest=self.dest(run_id),
                files=files or {},
            )
        )

    def kept(self, name, run_id="run-1"):
        return json.loads((self.dest(run_id) / name).read_text())

    def assert_cleaned_up(self, run_id="run-1"):
        assert not (self.sample.runs_root / run_id).exists(), "the throwaway folder is still there"


@pytest.fixture
def attempt(runner, sample):
    return Tries(runner, sample)


@pytest.fixture
def probed(runner, sample):
    """The same, with a `claude` that first notes what it can see."""
    return Tries(runner, sample, claude_bin=str(sample.probe))


def sha(text):
    return hashlib.sha256(text.encode()).hexdigest()


# --- what the agent gets ------------------------------------------------------------------


def test_the_agent_gets_the_folder_copy_the_input_files_and_the_folders_variables(probed, sample, tmp_path):
    statement = write(tmp_path / "stored" / "0a1b2c", "Closing balance 4321.17\n")
    probed(files={"inputs/statement.txt": statement})

    [seen], [call] = sample.seen(), sample.calls()
    assert seen["work"] == {"inputs/statement.txt": "Closing balance 4321.17\n"}
    assert Path(seen["plugin_dir"]).name == "gl", "skills are called by the plugin's name, not the folder's title"
    assert seen["plugin"]["skills/gl-recon/SKILL.md"] == SKILL
    assert seen["plugin"]["assets/policy.txt"] == "Tolerance: 0.50\n"
    assert call["env"]["LEDGER_REGION"] == "emea"
    assert call["model"] == MODEL


def test_a_bare_skill_is_mounted_under_its_own_name(probed, sample, tmp_path):
    """A stored version sits in a folder named after its hash, which must not become the skill's namespace."""
    write(tmp_path / "bare" / "SKILL.md", "---\nname: contract-review\ndescription: Review.\n---\nRead it.\n")
    folder = sample.register(tmp_path / "bare", "contracts")
    version_dir = sample.store.path("versions", sample.version("contracts")["hash"])
    probed(folder=folder, version_dir=version_dir)

    assert Path(sample.seen()[0]["plugin_dir"]).name == "contract-review"


def test_the_fake_tools_answer_from_the_tests_data_and_every_call_is_logged(attempt, sample):
    sample.script({"tool_calls": [READ_BALANCE], "result": "Balance found."})
    outcome = attempt()

    assert outcome.status == "done"
    [step] = [step for step in trace.parse(attempt.dest()).steps if step.kind == "tool"]
    assert step.name == "mcp__internal-gl__get_balances"
    assert "4321.17" in step.output
    [logged] = [json.loads(line) for line in (attempt.dest() / "tool_calls.jsonl").read_text().splitlines()]
    assert (logged["server"], logged["tool"], logged["arguments"]) == (
        "internal-gl", "get_balances", {"account": "1000"},
    )  # fmt: skip


@pytest.mark.parametrize(
    "start, prefix",
    [
        ({"how": "named", "name": "gl:gl-recon"}, "/gl:gl-recon "),
        ({"how": "natural"}, ""),
        ({"how": "natural", "name": "gl:gl-recon"}, ""),
        (None, ""),
    ],
)
def test_only_a_named_start_puts_the_skill_before_the_prompt(attempt, sample, start, prefix):
    attempt(**({"start": start} if start else {}))

    expected = prefix + "Reconcile november.\nWrite report.md."
    assert sample.calls()[0]["prompt"] == expected
    assert attempt.kept("meta.json")["prompt"] == expected


def test_the_agent_is_marked_as_an_eval_run(attempt, sample):
    """The hook that logs hand runs looks for this mark."""
    attempt()
    assert sample.calls()[0]["env"]["EVALCORE_RUN"] == "1"


def test_two_runs_at_once_never_see_each_others_files(probed, sample, tmp_path):
    sample.script({"sleep_s": 0.5, "result": "ok"})
    outcomes = {}

    def go(name):
        files = {f"{name}.txt": write(tmp_path / "stored" / name, f"only for {name}")}
        outcomes[name] = probed(name, files=files)

    threads = [threading.Thread(target=go, args=(name,)) for name in ("first", "second")]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(20)

    assert {name: outcome.status for name, outcome in outcomes.items()} == {"first": "done", "second": "done"}
    runs_root = str(sample.runs_root.resolve())
    by_name = {next(iter(seen["work"])).removesuffix(".txt"): seen for seen in sample.seen()}
    assert set(by_name) == {"first", "second"}
    for name, other in (("first", "second"), ("second", "first")):
        assert by_name[name]["work"] == {f"{name}.txt": f"only for {name}"}
        disk = by_name[name]["settings"]["sandbox"]["filesystem"]
        assert runs_root in disk["denyRead"]
        opened = [*disk["allowRead"], *disk["allowWrite"], *by_name[name]["settings"]["permissions"]["allow"]]
        assert not [entry for entry in opened if f"{runs_root}/{other}" in entry]


# --- what comes back and what is kept -----------------------------------------------------


def test_everything_in_the_data_layout_is_kept(attempt, sample, tmp_path):
    statement = write(tmp_path / "stored" / "0a1b2c", "Closing balance\n")
    sample.script({"files": {"out/report.md": "4321.17"}, "result": "Written."})
    attempt(files={"statement.txt": statement})

    dest = attempt.dest()
    assert KEPT <= {path.name for path in dest.iterdir()}
    assert attempt.kept("before.json") == {"statement.txt": sha("Closing balance\n")}
    after = {path.relative_to(dest / "after").as_posix() for path in (dest / "after").rglob("*") if path.is_file()}
    assert after == {"out/report.md"}
    assert (dest / "after" / "out" / "report.md").read_text() == "4321.17"
    with tarfile.open(dest / "workspace.tar") as archive:
        names = {name.removeprefix("./") for name in archive.getnames()}
    assert {"statement.txt", "out/report.md"} <= names
    attempt.assert_cleaned_up()


def test_meta_says_exactly_what_was_run(attempt, sample):
    write(sample.source / "hooks" / "hooks.json", '{"hooks": {}}')
    folders.scan(sample.store, "gl-reconciler")
    outcome = attempt()

    meta, [call] = attempt.kept("meta.json"), sample.calls()
    assert meta["argv"][-len(call["argv"]) :] == call["argv"]
    assert meta["model"] == MODEL
    assert meta["cli_version"] == "2.1.355"
    assert meta["folder_version"] == sample.version()["hash"]
    assert meta["exit_code"] == 0
    assert meta["duration_ms"] == outcome.duration_ms > 0
    assert meta["started_at"][:2] == "20" and meta["started_at"].endswith("Z")
    assert meta["left_out"] == ["hooks"]


def test_the_outcome_has_the_numbers_of_the_run(attempt, sample):
    sample.script({"result": "The balance is 4321.17."})
    outcome = attempt()

    assert (outcome.status, outcome.error, outcome.rate_limit) == ("done", None, None)
    assert outcome.final_text == "The balance is 4321.17."
    assert outcome.cost_usd == 0.0125
    assert (outcome.tokens_in, outcome.tokens_out) == (3210, 45)
    assert outcome.cli_version == "2.1.355"


@pytest.mark.parametrize("name", ["stream_foreground_subagent", "stream_background_subagent"])
def test_the_outcome_agrees_with_the_trace_of_a_recorded_run(attempt, sample, name):
    """With subagents there can be several results, and the tokens are spread over models."""
    sample.script({"stream": str(RECORDINGS / f"{name}.jsonl")})
    outcome = attempt()

    assert (attempt.dest() / "raw.jsonl").read_bytes() == (RECORDINGS / f"{name}.jsonl").read_bytes()
    parsed = trace.parse(attempt.dest())
    assert parsed.cost_usd and parsed.final_text, "the recording should have both"
    for field in ("final_text", "cost_usd", "tokens_in", "tokens_out", "cli_version"):
        assert getattr(outcome, field) == getattr(parsed, field), field


# --- when something fails -----------------------------------------------------------------


def stream(sample, *events):
    path = write(sample.root / "fake" / "stream.jsonl", "".join(json.dumps(event) + "\n" for event in events))
    return str(path)


INIT = {"type": "system", "subtype": "init", "model": MODEL, "claude_code_version": "2.1.355"}
SAID = {"type": "assistant", "message": {"role": "assistant", "content": [{"type": "text", "text": "Halfway there"}]}}


def test_a_timeout_is_an_error_that_keeps_the_partial_log_and_files(attempt, sample):
    sample.script({"stream": stream(sample, INIT, SAID), "files": {"draft.md": "half"}, "sleep_s": 60})
    outcome = attempt(run={"timeout_s": 4})  # enough for a busy laptop to start the fake

    assert outcome.status == "error"
    assert "4 s" in outcome.error and "time" in outcome.error.lower()
    assert outcome.duration_ms >= 4000
    assert json.loads((attempt.dest() / "raw.jsonl").read_text().splitlines()[0])["subtype"] == "init"
    assert (attempt.dest() / "after" / "draft.md").read_text() == "half"
    assert attempt.kept("meta.json")["prompt"]
    attempt.assert_cleaned_up()


def test_an_agent_that_stops_with_an_error_is_an_error(attempt, sample):
    failed = {"type": "result", "subtype": "error_during_execution", "is_error": True, "result": "Tool loop broke"}
    sample.script({"stream": stream(sample, INIT, SAID, failed), "files": {"draft.md": "half"}, "exit_code": 1})
    outcome = attempt()

    assert outcome.status == "error"
    assert "Tool loop broke" in outcome.error
    assert (attempt.dest() / "after" / "draft.md").read_text() == "half"
    assert attempt.kept("meta.json")["exit_code"] == 1
    attempt.assert_cleaned_up()


def test_an_agent_that_crashes_midway_is_an_error(attempt, sample):
    sample.script({"stream": stream(sample, INIT, SAID), "stderr": "segmentation fault", "exit_code": 139})
    outcome = attempt()

    assert outcome.status == "error"
    assert "segmentation fault" in outcome.error
    assert KEPT <= {path.name for path in attempt.dest().iterdir()}
    attempt.assert_cleaned_up()


def test_a_rate_limit_is_an_infrastructure_error_with_its_reset_time(attempt, sample):
    sample.script({"rate_limited": True, "resets_at": RESETS_AT, "files": {"draft.md": "half"}})
    outcome = attempt()

    assert outcome.status == "infra_error"
    assert (outcome.rate_limit.resets_at, outcome.rate_limit.kind) == (RESETS_AT, "five_hour")
    assert "limit" in outcome.error.lower()
    assert "rate_limit_event" in (attempt.dest() / "raw.jsonl").read_text()
    assert (attempt.dest() / "after" / "draft.md").exists()
    attempt.assert_cleaned_up()


def result(text, is_error):
    return {"type": "result", "subtype": "success", "is_error": is_error, "result": text}


def test_a_limit_reported_with_a_successful_result_is_a_good_run(attempt, sample):
    info = {"status": "rejected", "resetsAt": RESETS_AT, "rateLimitType": "five_hour"}
    limit = {"type": "rate_limit_event", "rate_limit_info": info}
    sample.script({"stream": stream(sample, INIT, SAID, limit, result("All reconciled.", False), limit)})
    outcome = attempt()

    assert (outcome.status, outcome.error, outcome.rate_limit) == ("done", None, None)
    assert outcome.final_text == "All reconciled."


@pytest.mark.parametrize(
    "text",
    [
        "Not logged in",
        "Please run /login",
        "Invalid API key · Fix external API key",
        "API Error: 401 OAuth token has expired. Please obtain a new token.",
    ],
)
def test_a_missing_login_is_an_infrastructure_error_that_says_what_to_do(attempt, sample, text):
    sample.script({"stream": stream(sample, INIT, result(text, True)), "exit_code": 1})
    outcome = attempt()

    assert (outcome.status, outcome.login_required, outcome.rate_limit) == ("infra_error", True, None)
    assert "log in" in outcome.error and "`claude`" in outcome.error
    assert "result" in (attempt.dest() / "raw.jsonl").read_text()
    attempt.assert_cleaned_up()


@pytest.mark.parametrize(
    "last, exit_code, status",
    [
        (result("The guide says: Not logged in? Please run /login.", False), 0, "done"),
        (result("Tool loop broke", True), 1, "error"),
    ],
    ids=["in the answer", "in the text before another error"],
)
def test_an_agent_that_only_writes_about_logging_in_is_not_affected(attempt, sample, last, exit_code, status):
    block = {"type": "text", "text": "Invalid API key. Please run /login"}
    wrote = {"type": "assistant", "message": {"role": "assistant", "content": [block]}}
    sample.script({"stream": stream(sample, INIT, wrote, last), "exit_code": exit_code})
    outcome = attempt()

    assert (outcome.status, outcome.login_required) == (status, False)


def test_a_missing_sandbox_is_an_infrastructure_error(attempt, sample):
    """`claude` refuses before its first event, so no agent ever ran."""
    message = "Error: sandbox required but unavailable"
    sample.script({"stream": stream(sample), "stderr": message, "exit_code": 1})
    outcome = attempt()

    assert outcome.status == "infra_error"
    assert message in outcome.error
    assert outcome.rate_limit is None
    assert attempt.kept("meta.json")["exit_code"] == 1
    attempt.assert_cleaned_up()


def test_a_missing_claude_is_an_infrastructure_error(runner, sample, tmp_path):
    attempt = Tries(runner, sample, claude_bin=str(tmp_path / "no-such-claude"))
    outcome = attempt()

    assert outcome.status == "infra_error"
    assert "no-such-claude" in outcome.error
    meta = attempt.kept("meta.json")
    assert meta["prompt"] and meta["exit_code"] is None
    attempt.assert_cleaned_up()


@pytest.mark.parametrize(
    "problem, reason",
    [
        ({"tools": {"internal-gl": {"tables": {"balances": [{"acct": "1000"}]}}}}, "account"),
        ({"workspace": "shop"}, "shop"),
        ({"files": {"../escape.txt": Path(__file__)}}, "escape.txt"),
    ],
    ids=["mistake in the tool data", "no such workspace", "input file outside"],
)
def test_a_run_that_cannot_be_prepared_is_an_infrastructure_error(attempt, sample, problem, reason):
    outcome = attempt(**problem)

    assert outcome.status == "infra_error"
    assert reason in outcome.error
    assert attempt.kept("meta.json")["prompt"]
    assert sample.calls() == [], "claude must not start"
    attempt.assert_cleaned_up()


def test_a_credential_in_the_folders_variables_stops_the_run(attempt, sample):
    folder = {**sample.folder, "config": {**sample.folder["config"], "env": {"ANTHROPIC_API_KEY": "sk-secret"}}}
    outcome = attempt(folder=folder)

    assert outcome.status == "infra_error"
    assert "ANTHROPIC_API_KEY" in outcome.error
    assert "sk-secret" not in outcome.error + (attempt.dest() / "meta.json").read_text()


def test_an_agent_that_replaces_its_work_folder_is_still_cleaned_up(runner, sample, tmp_path):
    precious = write(tmp_path / "precious" / "keep.txt", "keep")
    swap = executable(
        tmp_path / "swap",
        '#!/bin/sh\nwork=$(pwd)\necho \'{"type":"system","subtype":"init"}\'\n'
        f'mv "$work" "$work-moved"\nln -s "{precious.parent}" "$work"\n',
    )
    attempt = Tries(runner, sample, claude_bin=str(swap))
    outcome = attempt()

    assert outcome.status in ("error", "infra_error") and outcome.error
    assert "init" in (attempt.dest() / "raw.jsonl").read_text()
    assert attempt.kept("meta.json")["prompt"]
    attempt.assert_cleaned_up()
    assert precious.read_text() == "keep"


# --- discarding what a killed evalcore left behind ----------------------------------------


@pytest.fixture
def leftover(sample):
    """Run folders as a hard kill leaves them, each with a process that still works in it."""
    processes = []

    def make(run_id):
        ws = workspace.prepare(
            run_id, sample.version_dir(), "gl", files={}, template=None, mcp_servers={}, env={}, tool_env=None,
            runs_root=sample.runs_root,
        )  # fmt: skip
        process = subprocess.Popen(["/bin/sleep", "60"], cwd=ws.work, start_new_session=True)
        processes.append(process)
        return ws, process

    yield make
    for process in processes:
        process.kill()
        process.wait()


def test_discard_stops_the_processes_and_removes_the_folder_of_that_run_only(attempt, leftover):
    ws, process = leftover("run-1")
    other, other_process = leftover("run-10")
    write(ws.work / "closed" / "file.txt", "x")
    (ws.work / "closed").chmod(0)  # as an agent can do
    attempt.agent.discard("run-1")

    assert process.wait(5) == -9
    assert not ws.root.exists()
    assert other.work.is_dir() and other_process.poll() is None
    attempt.agent.discard("run-1")  # nothing is left, so nothing happens


def test_discard_does_nothing_before_the_first_run(attempt):
    attempt.agent.discard("run-1")


@pytest.mark.parametrize("run_id", ["", ".", "..", "../precious", "run-1/work", "/", "ABSOLUTE"])
def test_discard_refuses_anything_but_a_plain_run_id(attempt, leftover, tmp_path, run_id):
    ws, process = leftover("run-1")
    precious = write(tmp_path / "precious" / "keep.txt", "keep")
    with pytest.raises(ValueError):
        attempt.agent.discard(str(precious.parent) if run_id == "ABSOLUTE" else run_id)

    assert precious.read_text() == "keep"
    assert ws.work.is_dir() and process.poll() is None


# --- workspace templates ------------------------------------------------------------------

BUILD = """
import uuid
from pathlib import Path
Path("built.txt").write_text(uuid.uuid4().hex)
Path("copied.txt").write_text(Path("models/orders.sql").read_text())
"""


@pytest.fixture
def shop(sample):
    write(sample.workspaces / "shop" / "models" / "orders.sql", "select 1")
    return sample.workspaces / "shop"


def files_in(folder):
    return {path.relative_to(folder).as_posix(): path.read_bytes() for path in folder.rglob("*") if path.is_file()}


def test_a_template_without_a_script_is_copied_with_the_input_files_on_top(probed, sample, shop, tmp_path):
    write(shop / "README.md", "The shop")
    changed = write(tmp_path / "stored" / "0a1b2c", "select 2")
    probed(workspace="shop", files={"models/orders.sql": changed})

    assert sample.seen()[0]["work"] == {"README.md": "The shop", "models/orders.sql": "select 2"}


def test_a_template_is_built_once_and_every_run_gets_a_fresh_copy(attempt, sample, shop):
    write(shop / "build.py", BUILD)
    source = files_in(shop)
    sample.script({"files": {"built.txt": "changed by the agent"}, "result": "ok"})
    assert attempt("run-1", workspace="shop").error is None
    assert attempt("run-2", workspace="shop").error is None

    first, second = (attempt.kept("before.json", run_id) for run_id in ("run-1", "run-2"))
    assert set(first) == {"built.txt", "copied.txt", "models/orders.sql"}, "the agent must not see build.py"
    assert first["copied.txt"] == sha("select 1")
    assert second == first
    assert files_in(shop) == source, "the build must not write in the folder's own files"


@pytest.mark.parametrize("changed", ["build.py", "models/orders.sql"])
def test_a_template_is_rebuilt_when_the_script_or_its_files_change(attempt, shop, changed):
    write(shop / "build.py", BUILD)
    attempt("run-1", workspace="shop")
    write(shop / changed, (shop / changed).read_text() + "\n# changed")
    attempt("run-2", workspace="shop")

    first, second = (attempt.kept("before.json", run_id) for run_id in ("run-1", "run-2"))
    assert first["built.txt"] != second["built.txt"]


def test_two_runs_that_need_the_same_template_at_once_both_get_all_of_it(attempt, shop):
    write(shop / "build.py", "import time\nopen('a', 'w').close()\ntime.sleep(0.4)\nopen('b', 'w').close()\n")
    threads = [threading.Thread(target=attempt, args=(name,), kwargs={"workspace": "shop"}) for name in ("x", "y")]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(20)

    for name in ("x", "y"):
        assert {"a", "b"} <= set(attempt.kept("before.json", name))


def test_the_script_runs_with_the_tool_environments_python_and_no_credentials(
    runner, sample, shop, tmp_path, monkeypatch
):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-secret")
    executable(tmp_path / "env" / "bin" / "python", f'#!/bin/sh\nTOOL_ENV=yes exec "{sys.executable}" "$@"\n')
    write(
        shop / "build.py",
        "import os\nopen('env.txt', 'w').write(f\"{os.environ.get('TOOL_ENV')} {os.environ.get('ANTHROPIC_API_KEY')}\")",
    )
    attempt = Tries(runner, sample, tool_env=tmp_path / "env")
    attempt(workspace="shop")

    assert attempt.kept("before.json")["env.txt"] == sha("yes None")


def test_a_failing_script_is_an_infrastructure_error_with_its_output(attempt, sample, shop):
    write(
        shop / "build.py",
        "import sys\nopen('half.txt', 'w').close()\nprint('loading payments')\nsys.exit('duckdb is not installed')",
    )
    for run_id in ("run-1", "run-2"):  # twice: a half-built template must not be used later
        outcome = attempt(run_id, workspace="shop")
        assert outcome.status == "infra_error"
        assert "loading payments" in outcome.error and "duckdb is not installed" in outcome.error
        assert outcome.rate_limit is None
        attempt.assert_cleaned_up(run_id)
    assert sample.calls() == []
