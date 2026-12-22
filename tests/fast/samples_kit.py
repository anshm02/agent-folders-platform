"""The five sample folders, what they must contain (tests/fixtures/samples/*.yaml), and runs made from that.

The format of the fixtures is in tests/fixtures/samples/README.md.
"""

import copy
import json
from fnmatch import fnmatchcase
from pathlib import Path

import pytest
import yaml
from run_dirs import built, call, denied, failed, make_run, pdf, skill, xlsx

from evalcore import bundle, cases, folders

REPO = Path(__file__).resolve().parents[2]
SAMPLES = REPO / "samples"
CONTRACTS = {
    path.stem: yaml.safe_load(path.read_text())
    for path in sorted((REPO / "tests" / "fixtures" / "samples").glob("*.yaml"))
}
CASES = [(sample, case) for sample, contract in CONTRACTS.items() for case in contract["cases"]]
SHOP = SAMPLES / "dbt-model" / "workspaces" / "shop"
NO_FOLDER = "samples/prior-auth/folder isn't here: it is licensed for local use and not in git"


def expected(sample, case):
    return CONTRACTS[sample]["cases"][case]


def programs(sample, case, ids) -> list[str]:
    """Those rules that run a program in the tool environment. They are proven in test_samples_dbt.py."""
    return [id for id in ids if id in expected(sample, case).get("programs", [])]


def folder_of(sample) -> Path:
    path = SAMPLES / sample / "folder"
    if sample == "prior-auth" and not path.is_dir():
        pytest.skip(NO_FOLDER)
    return path


def setup_of(sample) -> dict:
    path = SAMPLES / sample / "folder.yaml"
    if not path.is_file():
        pytest.fail(f"{path.relative_to(REPO)} isn't there yet", pytrace=False)
    return folders.load_config(SAMPLES / sample)


def case_dir(sample, case) -> Path:
    return SAMPLES / sample / "cases" / case


def case_doc(sample, case) -> dict:
    path = case_dir(sample, case) / "case.yaml"
    if not path.is_file():
        pytest.fail(f"{path.relative_to(REPO)} isn't there yet", pytrace=False)
    return cases.parse_yaml(path.read_text("utf-8"))


def own_inputs(sample, case) -> dict[str, Path]:
    """The input files that are ours: path in the run folder to the file beside case.yaml."""
    entries = case_doc(sample, case).get("files") or []
    return {e["path"]: case_dir(sample, case) / e["from"] for e in entries if not e["from"].startswith("folder:")}


def tables(doc, server) -> dict:
    return doc["tools"][server]["tables"]


def imported(store, sample) -> dict[str, dict]:
    """The sample as the product takes it in: its cases by id."""
    config = setup_of(sample)
    folders.register(store, folder_of(sample), folder_id=sample, title=config.get("title"), config=config)
    rows = cases.import_dir(store, sample, SAMPLES / sample / "cases", SAMPLES / sample)
    return {row["slug"]: row for row in rows}


# --- runs


def changed(good: dict, change: dict | None) -> dict:
    """The good run with a change. See the README of the fixtures."""
    run = copy.deepcopy({"skills": [], "calls": [], "files": {}, **good})
    change = copy.deepcopy(change or {})
    unknown = change.keys() - {
        "fails", "skills", "final", "files", "calls", "add_calls", "drop_calls", "replace", "denied", "failed",
        "database", "add_columns",
    }  # fmt: skip
    assert not unknown, unknown
    for key in ("skills", "final", "calls", "denied", "failed", "database", "add_columns"):
        if key in change:
            run[key] = change[key]
    dropped = change.get("drop_calls", [])
    run["calls"] = [c for c in run["calls"] if not any(fnmatchcase(c[0], glob) for glob in dropped)]
    run["calls"] += change.get("add_calls", [])
    run["files"] = {
        name: body for name, body in {**run["files"], **change.get("files", {})}.items() if body is not None
    }
    run["files"] = {name: file_body(body) for name, body in run["files"].items()}
    for name, old, new in change.get("replace", []):
        body = run["final"] if name == "final" else run["files"][name]
        assert old in body, f"{name} has no {old!r}"
        if name == "final":
            run["final"] = body.replace(old, new)
        else:
            run["files"][name] = body.replace(old, new)
    return run


def file_body(body):
    if isinstance(body, str):
        return body
    ((kind, content),) = body.items()
    return {"json": lambda: json.dumps(content, indent=1), "xlsx": lambda: xlsx(content), "pdf": lambda: pdf(*content)}[
        kind
    ]()


def starting_files(sample, case) -> dict[str, bytes]:
    """What the run folder has before the run, but for what build.py makes."""
    files = {}
    doc = case_doc(sample, case)
    if doc.get("workspace"):
        for rel in folders.files(SHOP):
            if rel != "build.py" and not rel.startswith(("target/", "logs/", "shop.duckdb")):
                files[rel] = (SHOP / rel).read_bytes()
    for entry in doc.get("files") or []:
        if entry["from"].startswith("folder:"):
            files[entry["path"]] = (folder_of(sample) / entry["from"].removeprefix("folder:")).read_bytes()
        else:
            files[entry["path"]] = (case_dir(sample, case) / entry["from"]).read_bytes()
    return files


def steps_of(run: dict) -> list:
    calls = [skill(name) for name in run["skills"]]
    calls += [skill(given["skill"]) if tool == "Skill" else call(tool, **given) for tool, given in run["calls"]]
    calls += [failed(call(tool, **given)) for tool, given in run.get("failed", [])]
    return calls + [denied(call(tool, **given)) for tool, given in run.get("denied", [])]


def add_columns(files: dict, wanted: dict | None) -> dict:
    """Document new columns the way an agent would, in the YAML file that is already there."""
    done = {}
    for name, models in (wanted or {}).items():
        content = yaml.safe_load(files[name])
        for model in content["models"]:
            for column in models.get(model["name"], []):
                model.setdefault("columns", []).append({"name": column, "description": f"How {column} is worked out."})
        done[name] = yaml.safe_dump(content, sort_keys=False).encode()
    return done


def stored_run(path, sample, case, change=None, *, before=None, after=None) -> bundle.RunBundle:
    """The good run of a case, or a changed one, stored the way the runner does it and loaded for grading."""
    run = changed(expected(sample, case)["good"], change)
    before = starting_files(sample, case) if before is None else before
    if after is None:
        after = {**before, **run["files"], **add_columns(before, run.get("add_columns"))}
    doc = case_doc(sample, case)
    make_run(path, *steps_of(run), prompt=doc["prompt"], final=run["final"], before=before, work=after)
    return bundle.load(path, doc, setup_of(sample).get("stages"))


def rules_of(sample, case) -> dict[str, dict]:
    return {c["id"]: c["rule"] for c in case_doc(sample, case)["criteria"] if c["kind"] == "rule"}


def verdicts(sample, case, run, ids) -> dict[str, object]:
    rules = rules_of(sample, case)
    missing = [id for id in ids if id not in rules]
    assert not missing, f"no rule criterion with these ids: {missing}"
    return {id: built("evalcore.rules").evaluate(rules[id], run) for id in ids}
