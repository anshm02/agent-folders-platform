#!/usr/bin/env python3
"""Copies the chosen real runs into the answer key and writes their labels.

  uv run python answer_key/make_items.py [item ...]         all items, or only these

What to copy stands in answer_key/<half>/recipes.yaml: a list of
  item     neutral name, such as k017
  base     run directory under data/
  source   good (a run of the unchanged folder) | broken (a run of a copy with changed instructions)
  copy     which copy, for a broken run
  note     what is special about the run
  labels   {criterion id: [verdict, because]}
Each run goes unchanged to data/answer_key/<half>/<item>/ with its test in case.json, its label file to
answer_key/<half>/<item>.json, and the list for the blind second pass to answer_key/blind.json.
"""
import argparse
import json
import pathlib
import shutil

import yaml

ROOT = pathlib.Path(__file__).resolve().parents[1]
KEY, DATA = ROOT / "answer_key", ROOT / "data"
HALVES = ("tuning", "held_out")


def build(recipe, half):
    base, dest = DATA / recipe["base"], DATA / "answer_key" / half / recipe["item"]
    if dest.exists():
        shutil.rmtree(dest)
    shutil.copytree(base, dest, symlinks=True)
    meta = json.loads((base / "meta.json").read_text())
    label = {
        "run_id": meta["run_id"], "folder": meta["folder"], "case": meta["case"], "source": recipe["source"],
        "base": recipe["base"], "note": recipe["note"],
        "labels": [{"criterion_id": criterion, "verdict": verdict, "because": because}
                   for criterion, (verdict, because) in recipe["labels"].items()],
    }
    text = json.dumps(label, indent=1, ensure_ascii=False)
    (KEY / half / f"{recipe['item']}.json").write_text(text + "\n", "utf-8")


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("items", nargs="*")
    args = parser.parse_args()
    blind = []
    for half in HALVES:
        path = KEY / half / "recipes.yaml"
        for recipe in yaml.safe_load(path.read_text("utf-8")) if path.exists() else []:
            if not args.items or recipe["item"] in args.items:
                build(recipe, half)
            meta = json.loads((DATA / recipe["base"] / "meta.json").read_text())
            blind.append({"item": recipe["item"], "half": half, "folder": meta["folder"], "case": meta["case"],
                          "criteria": sorted(recipe["labels"])})
    blind.sort(key=lambda entry: entry["item"])
    (KEY / "blind.json").write_text(json.dumps(blind, indent=1) + "\n", "utf-8")
    print(f"{len(args.items) or len(blind)} items built")


if __name__ == "__main__":
    main()
