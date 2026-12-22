#!/usr/bin/env python3
"""Real runs for the answer key, without any grade, so that whoever labels them can't see the grader's opinion.

  uv run python scripts/key_runs.py run SAMPLE OUT --models a,b [--tries 1] [--folder DIR] [--tests slug,slug]
  uv run python scripts/key_runs.py export DATA OUT          (the runs of an existing data folder)

SAMPLE is a folder such as samples/review-contract. --folder runs its tests on another copy of the agent folder,
for example one that is broken on purpose. The copy is registered under the same name, so no log shows which it was.
Each run goes to OUT/<run id>/ with its test in case.json; OUT/index.jsonl says what ran.
"""
import argparse
import json
import pathlib
import shutil

from evalcore import cases, folders, jobs
from evalcore.runner import ClaudeCodeRunner
from evalcore.store import Store

ROOT = pathlib.Path(__file__).resolve().parents[1]


def run(args):
    store, folder_id = Store(args.out / "store"), args.sample.name
    if folders.get(store, folder_id):
        raise SystemExit(f"{args.out} has runs already")
    source = args.folder or args.sample / "folder"
    folders.register(store, source, folder_id=folder_id, config=folders.load_config(args.sample))
    cases.import_dir(store, folder_id, args.sample / "cases", args.sample)
    chosen = [c for c in cases.list_cases(store, folder_id) if not args.tests or c["slug"] in args.tests.split(",")]
    for case in chosen:
        if case["status"] != "approved":
            cases.approve(store, case["id"], "answer key", case["version"])
    version = folders.current_version(store, folder_id)["id"]
    jobs.start_batch(store, folder_id, version, [c["id"] for c in chosen], args.models.split(","), args.tries, "all")
    runner = ClaudeCodeRunner(tool_env=ROOT / ".eval-env", trusted_roots=[args.sample.resolve().parent])
    jobs.Worker(store, runner, lambda *_: None, concurrency=2).run_until_idle()
    export(store, args.out)


def export(store, out):
    out.mkdir(parents=True, exist_ok=True)
    with (out / "index.jsonl").open("a") as index:
        for row in store.all("SELECT * FROM runs WHERE status = 'done' AND kind = 'test' ORDER BY case_id, model"):
            case = cases.get(store, row["case_id"], row["case_version"])
            shutil.copytree(store.path("runs", row["id"]), out / row["id"])
            (out / row["id"] / "case.json").write_text(json.dumps(case["doc"], indent=1, ensure_ascii=False))
            entry = {"run_id": row["id"], "folder": row["folder_id"], "case": case["slug"], "model": row["model"]}
            index.write(json.dumps(entry) + "\n")
            print(entry)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    new = commands.add_parser("run")
    new.add_argument("sample", type=pathlib.Path)
    new.add_argument("out", type=pathlib.Path)
    new.add_argument("--models", required=True)
    new.add_argument("--tries", type=int, default=1)
    new.add_argument("--folder", type=pathlib.Path)
    new.add_argument("--tests")
    old = commands.add_parser("export")
    old.add_argument("data", type=pathlib.Path)
    old.add_argument("out", type=pathlib.Path)
    args = parser.parse_args()
    if args.command == "run":
        run(args)
    else:
        export(Store(args.data), args.out)


if __name__ == "__main__":
    main()
