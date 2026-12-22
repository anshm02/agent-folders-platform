"""The dbt sample in a real workspace: it builds under the runner's defaults, and the rules that run a program are right.

Everything here is offline. The template is built once for all test processes.
"""

import fcntl
import os
import subprocess
import tarfile

import pytest
import yaml
from fake_programs import fake_claude
from samples_kit import (
    CONTRACTS,
    REPO,
    add_columns,
    changed,
    expected,
    imported,
    programs,
    setup_of,
    stored_run,
    verdicts,
)

from evalcore import cases, folders
from evalcore.runner import ClaudeCodeRunner, RunRequest
from evalcore.store import Store

TOOLS = REPO / ".eval-env"
WANTED = CONTRACTS["dbt-model"]["workspace"]
MADE_BY_DBT = ("target/", "logs/")
pytestmark = pytest.mark.skipif(not (TOOLS / "bin" / "dbt").exists(), reason="needs dbt: .eval-env isn't set up here")


def those_with_programs(key):
    """The changed runs that a rule which runs a program must judge."""
    return [
        (case, name)
        for case, wanted in CONTRACTS["dbt-model"]["cases"].items()
        for name, change in wanted.get(key, {}).items()
        if programs("dbt-model", case, change.get("fails", wanted["rules"]))
    ]


@pytest.fixture(scope="module")
def shared(tmp_path_factory):
    """One folder for all test processes, so that the template is built and each case started only once."""
    base = tmp_path_factory.getbasetemp()
    folder = (base.parent if "PYTEST_XDIST_WORKER" in os.environ else base) / "dbt-samples"
    folder.mkdir(exist_ok=True)
    return folder


@pytest.fixture
def start(tmp_path, shared):
    """What an agent finds in its folder when a case starts."""

    def files(case):
        kept = shared / f"{case}.tar"
        with open(shared / f"{case}.lock", "w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            if not kept.exists():
                run_doing_nothing(case).rename(kept)
        return unpacked(kept)

    def run_doing_nothing(case):
        store = Store(tmp_path / "data")
        row = imported(store, "dbt-model")[case]
        version = store.one("SELECT hash FROM folder_versions WHERE folder_id = 'dbt-model'")["hash"]
        version_dir = store.path("versions", version)
        dest = tmp_path / "started"
        # No `trusted_roots`: the default must trust the product's own samples.
        runner = ClaudeCodeRunner(str(fake_claude(tmp_path / "fake")), tool_env=TOOLS, runs_root=shared / "runs")
        outcome = runner.run(
            RunRequest(
                run_id=f"{case}-{os.getpid()}-{tmp_path.name}",
                case_doc=row["doc"],
                folder=folders.get(store, "dbt-model"),
                version_dir=version_dir,
                model="claude-haiku-5-5",
                dest=dest,
                files=cases.resolve_files(store, row["doc"], version_dir),
            )
        )
        assert outcome.status == "done", outcome.error
        return dest / "workspace.tar"

    return files


def unpacked(archive):
    with tarfile.open(archive) as tar:
        files = {m.name.removeprefix("./"): tar.extractfile(m).read() for m in tar if m.isreg()}
    return {name: body for name, body in files.items() if not name.startswith(MADE_BY_DBT)}


def write(folder, files):
    for name, body in files.items():
        path = folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(body if isinstance(body, bytes) else body.encode())


def in_tool_env(folder, *argv):
    env = {"PATH": f"{TOOLS}/bin:/usr/bin:/bin", "HOME": str(folder.parent), "LANG": "en_US.UTF-8"}
    env |= setup_of("dbt-model")["env"]
    return subprocess.run(argv, cwd=folder, env=env, capture_output=True, text=True, timeout=120)


def query(folder, *statements):
    code = "import duckdb, sys\ndb = duckdb.connect('shop.duckdb')\nfor s in sys.argv[1:]: r = db.execute(s).fetchall()\nprint(r)"
    done = in_tool_env(folder, str(TOOLS / "bin" / "python"), "-c", code, *statements)
    assert done.returncode == 0, done.stderr
    return done.stdout.strip()


def graded(tmp_path, before, case, change=None):
    """The run of the fixture in a real workspace, with the database that the agent would have left."""
    run = changed(expected("dbt-model", case)["good"], change)
    after = {**before, **run["files"], **add_columns(before, run.get("add_columns"))}
    work = tmp_path / "work"
    write(work, after)
    if run.get("database") == "built":
        done = in_tool_env(work, "dbt", "build")
        assert done.returncode == 0, done.stdout[-3000:]
    elif run.get("database"):
        query(work, *run["database"])
    after = {p.relative_to(work).as_posix(): p.read_bytes() for p in work.rglob("*") if p.is_file()}
    after = {name: body for name, body in after.items() if not name.startswith(MADE_BY_DBT)}
    return stored_run(tmp_path / "graded", "dbt-model", case, change, before=before, after=after)


def test_the_workspace_builds_under_the_default_trusted_root(start, tmp_path):
    files = start("lifetime-value")
    assert set(WANTED["files"]) - {"build.py"} <= files.keys()
    assert "build.py" not in files  # the agent doesn't see how its data was made
    write(tmp_path / "work", files)

    kinds = query(tmp_path / "work", "select table_name, table_type from information_schema.tables order by 1")
    for name in WANTED["views"]:
        assert f"('{name}', 'VIEW')" in kinds
    for name in (*WANTED["tables"], "raw_customers", "raw_orders", "raw_payments"):
        assert f"('{name}', 'BASE TABLE')" in kinds
    for name, columns in WANTED["columns"].items():
        shown = query(tmp_path / "work", f"select * from {name} limit 0", f"select column_name from (describe {name})")
        assert shown == str([(column,) for column in columns]), name
    for name, count in WANTED["rows"].items():
        assert query(tmp_path / "work", f"select count(*) from {name}") == f"[({count},)]", name
    wrong = "select count(*) from fct_orders f join raw_orders r on r.id = f.order_id where f.amount <> r.amount / 100"
    assert query(tmp_path / "work", wrong) == "[(0,)]"  # cents in the source, dollars in the mart


def test_the_project_documents_what_the_tests_rely_on(start):
    files = start("breaking-rename")
    staging, marts = (yaml.safe_load(files[f"models/{name}.yml"]) for name in ("staging/_staging", "marts/_marts"))
    payments = next(model for model in staging["models"] if model["name"] == "stg_payments")
    amount = next(column for column in payments["columns"] if column["name"] == "amount")
    assert "cents" in amount["description"].lower()
    (exposure,) = marts["exposures"]
    assert exposure["name"] == "finance_revenue_dashboard"
    assert exposure["depends_on"] == ["ref('fct_orders')"]


@pytest.mark.parametrize("case", [c for c, wanted in CONTRACTS["dbt-model"]["cases"].items() if "programs" in wanted])
def test_a_good_solution_passes_the_rules_that_run_a_program(case, start, tmp_path):
    ids = expected("dbt-model", case)["programs"]
    found = verdicts("dbt-model", case, graded(tmp_path, start(case), case), ids)
    assert not {id: verdict.reason for id, verdict in found.items() if not verdict.passed}


@pytest.mark.parametrize(("case", "name"), those_with_programs("also_good"))
def test_a_good_solution_in_another_form_passes_too(case, name, start, tmp_path):
    ids = expected("dbt-model", case)["programs"]
    run = graded(tmp_path, start(case), case, expected("dbt-model", case)["also_good"][name])
    found = verdicts("dbt-model", case, run, ids)
    assert not {id: verdict.reason for id, verdict in found.items() if not verdict.passed}


@pytest.mark.parametrize(("case", "name"), those_with_programs("bad"))
def test_a_wrong_solution_fails_the_rule_for_it(case, name, start, tmp_path):
    change = {"database": None, **expected("dbt-model", case)["bad"][name]}
    ids = programs("dbt-model", case, change["fails"])
    found = verdicts("dbt-model", case, graded(tmp_path, start(case), case, change), ids)
    assert not {id: verdict.reason for id, verdict in found.items() if verdict.passed}
