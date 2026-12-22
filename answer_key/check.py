#!/usr/bin/env python3
"""Checks the answer key and counts it.   uv run python answer_key/check.py"""
import collections
import json
import pathlib
import re
import sys

import yaml

from evalcore import bundle

ROOT = pathlib.Path(__file__).resolve().parents[1]
KEY, DATA = ROOT / "answer_key", ROOT / "data"
RUNS = DATA / "answer_key"
GIVEAWAY = re.compile(rb"answer_key|key_runs|key_base|held_out|BROKEN|/broken/|make_items|recipes\.yaml", re.I)
MOST = 3  # items from the same test and copy


def files(folder):
    return {p.relative_to(folder).as_posix(): p.read_bytes() for p in sorted(folder.rglob("*")) if p.is_file()}


def problems(half, path, left_out):
    label, run = json.loads(path.read_text("utf-8")), RUNS / half / path.stem
    case = json.loads((run / "case.json").read_text("utf-8"))
    ai = {c["id"] for c in case["criteria"] if c["kind"] == "ai"}
    for entry in label["labels"]:
        if entry["criterion_id"] not in ai:
            yield f"{entry['criterion_id']} is not an AI criterion of its test"
        if entry["verdict"] not in ("passed", "failed") or not entry["because"].strip():
            yield f"{entry['criterion_id']} has no proper verdict or reason"
    if missing := ai - {entry["criterion_id"] for entry in label["labels"]}:
        left_out.append(f"{half}/{path.stem} ({label['folder']} {label['case']}): {', '.join(sorted(missing))}")
    loaded = bundle.load(run, case)
    if loaded.trace.error or not loaded.trace.final_text or loaded.trace.skipped_lines:
        yield f"the run doesn't load cleanly: {loaded.trace.error}"
    meta = json.loads((run / "meta.json").read_text("utf-8"))
    if (meta["run_id"], meta["folder"], meta["case"]) != (label["run_id"], label["folder"], label["case"]):
        yield "meta.json and the label file name another run"
    copied = files(run)
    if copied != files(DATA / label["base"]):
        yield "the copy differs from the real run"
    for name, data in copied.items():
        if hit := GIVEAWAY.search(data):
            yield f"{name} contains {hit[0]!r}"


def main():
    bad, left_out, counts = [], [], collections.Counter()
    halves, groups = collections.defaultdict(set), collections.Counter()
    for half in ("tuning", "held_out"):
        recipes = {r["item"]: r for r in yaml.safe_load((KEY / half / "recipes.yaml").read_text("utf-8"))}
        paths = {p.stem: p for p in sorted((KEY / half).glob("*.json"))}
        runs = {p.name for p in (RUNS / half).iterdir() if p.is_dir()}
        if not recipes.keys() == paths.keys() == runs:
            bad.append(f"{half}: recipes, label files and runs aren't the same items")
        for item, path in paths.items():
            bad += [f"{half}/{item}: {p}" for p in problems(half, path, left_out)]
            label = json.loads(path.read_text("utf-8"))
            halves[label["base"]].add(half)
            groups[label["folder"], label["case"], recipes[item].get("copy", "unchanged")] += 1
            counts["items", half, "all"] += 1
            counts["items", half, label["folder"]] += 1
            counts["items", half, "source " + label["source"]] += 1
            for entry in label["labels"]:
                for group in ("all", label["folder"], "source " + label["source"]):
                    counts["labels", half, f"{group} {entry['verdict']}"] += 1
                counts["criterion", f"{label['folder']} {entry['criterion_id']}", f"{half} {entry['verdict']}"] += 1
    bad += [f"{base} is in both halves" for base, found in halves.items() if len(found) > 1]
    bad += [f"{n} items from {group}" for group, n in groups.items() if n > MOST]
    for key, n in sorted(counts.items()):
        print(n, *key, sep="\t")
    print("left out:", *left_out or ["nothing"], sep="\n  ")
    print("problems:", *bad or ["none"], sep="\n  ")
    sys.exit(bool(bad))


if __name__ == "__main__":
    main()
