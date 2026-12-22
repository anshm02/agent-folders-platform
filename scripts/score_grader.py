#!/usr/bin/env python3
"""Score one AI grader version against the answer key.

  uv run python scripts/score_grader.py --version v1 --set tuning
  uv run python scripts/score_grader.py --version v1 --set held_out --repeats 3 --check

Labels:  answer_key/<set>/<item>.json
Runs:    data/answer_key/<set>/<item>/  (a run directory plus case.json)
Grades are cached in data/grader_scores/<version>/<set>/, so an interrupted score resumes.
A cached grade is reused only while the run, the labelled criteria, the grader's code and that version are unchanged.
Held-out misses are stored only under a held_out/ directory, which the grader tuner can't read.
Human reviews in the database overrule the builder's labels.
"""
import argparse
import collections
import concurrent.futures as cf
import hashlib
import itertools
import json
import os
import pathlib
import sys
import time

ROOT = pathlib.Path(__file__).resolve().parents[1]
DATA = pathlib.Path(os.environ.get("EVALCORE_DATA", ROOT / "data"))
TARGETS = {"agreement": 0.90, "false_pass_rate": 0.05, "consistency": 0.95, "quotes_verified": 1.0}
VERDICTS = ("passed", "failed")


def load_items(split):
    items = []
    for path in sorted((ROOT / "answer_key" / split).glob("*.json")):
        label = json.loads(path.read_text())
        label["run_dir"] = DATA / "answer_key" / split / path.stem
        label["item"] = path.stem
        case = json.loads((label["run_dir"] / "case.json").read_text())
        known = {c["id"]: c["text"] for c in case["criteria"] if c["kind"] == "ai"}
        for entry in label["labels"]:
            if entry["verdict"] not in VERDICTS:
                sys.exit(f"{path}: verdict must be one of {VERDICTS}, not {entry['verdict']!r}")
            if entry["criterion_id"] not in known:
                sys.exit(f"{path}: {entry['criterion_id']!r} is not an AI criterion of its test")
            entry["text"] = known[entry["criterion_id"]]
        items.append(label)
    return items


def human_labels():
    """{(run_id, criterion_id, the criterion's text): verdict}; the latest review wins."""
    if not (DATA / "evalcore.db").exists():
        return {}
    from evalcore.store import Store

    rows = Store(DATA).all("SELECT run_id, criterion_id, criterion_text, human_verdict FROM reviews ORDER BY id")
    return {(r["run_id"], r["criterion_id"], r["criterion_text"]): r["human_verdict"] for r in rows}


def cache_key(item, version):
    from evalcore import grader

    code = pathlib.Path(grader.__file__).parent
    files = sorted(p for p in item["run_dir"].rglob("*") if p.is_file())
    files += sorted(code.glob("*.py")) + [code.parent / f"{name}.py" for name in (*grader.SHARED_CODE, "stored_workspace")]
    files += sorted(p for p in (code / "versions" / version).rglob("*") if p.is_file())
    digest = hashlib.sha256(json.dumps(sorted(label["criterion_id"] for label in item["labels"])).encode())
    for path in files:  # named inside the run or the package, so that a grade counts in every checkout
        home = item["run_dir"] if path.is_relative_to(item["run_dir"]) else code.parent
        digest.update(f"{path.relative_to(home)}\0{hashlib.sha256(path.read_bytes()).hexdigest()}\0".encode())
    return digest.hexdigest()


def grade_once(item, version, repeat, split):
    from evalcore import bundle, grader

    out = DATA / "grader_scores" / version / split / f"{item['item']}__{repeat}.json"
    key = cache_key(item, version)
    if out.exists():
        cached = json.loads(out.read_text())
        if cached.get("key") == key:
            return cached
    case = json.loads((item["run_dir"] / "case.json").read_text())
    wanted = {label["criterion_id"] for label in item["labels"]}
    criteria = [c for c in case["criteria"] if c["kind"] == "ai" and c["id"] in wanted]
    delay = 30
    for attempt in range(6):
        try:
            grades = grader.grade(bundle.load(item["run_dir"], case), criteria, version)
            break
        except grader.RateLimited as limit:
            if attempt == 5:
                raise
            until_reset = (limit.resets_at or 0) - time.time() + 60
            time.sleep(max(delay, until_reset))
            delay *= 2
    result = {"key": key, "grades": [g.to_dict() for g in grades]}
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(result, indent=1))
    return result


def score(items, results, repeats, humans):
    rows, quotes_total, quotes_ok, consistent, compared = [], 0, 0, 0, 0
    for item in items:
        runs = [{g["criterion_id"]: g for g in results[item["item"], r]["grades"]} for r in range(repeats)]
        for label in item["labels"]:
            cid = label["criterion_id"]
            truth = label["verdict"]
            if item["source"] != "planted":  # a planted item is an edited copy; the review was of the original
                truth = humans.get((item.get("run_id"), cid, label["text"]), truth)
            verdicts = [run[cid]["verdict"] for run in runs]
            for run in runs:
                for quote in run[cid]["evidence"]:
                    quotes_total += 1
                    quotes_ok += bool(quote["verified"])
            if repeats > 1:
                compared += 1
                consistent += len(set(verdicts)) == 1
            for repeat, verdict in enumerate(verdicts):
                rows.append({"item": item["item"], "folder": item["folder"], "source": item["source"],
                             "criterion_id": cid, "truth": truth, "got": verdict, "repeat": repeat,
                             "because": label["because"], "reason": runs[repeat][cid]["reason"]})
    fails = [r for r in rows if r["truth"] == "failed"]
    passes = [r for r in rows if r["truth"] == "passed"]
    ratio = lambda part, whole: round(part / whole, 4) if whole else None
    summary = {
        "items": len(items), "labels": sum(len(i["labels"]) for i in items), "repeats": repeats,
        "agreement": ratio(sum(r["truth"] == r["got"] for r in rows), len(rows)),
        "false_pass_rate": ratio(sum(r["got"] == "passed" for r in fails), len(fails)),
        "false_passes": sum(r["got"] == "passed" for r in fails), "should_fail": len(fails),
        "false_fail_rate": ratio(sum(r["got"] == "failed" for r in passes), len(passes)),
        "false_fails": sum(r["got"] == "failed" for r in passes), "should_pass": len(passes),
        "consistency": ratio(consistent, compared) if repeats > 1 else None,
        "quotes_verified": ratio(quotes_ok, quotes_total), "quotes": quotes_total,
    }
    by_folder = collections.defaultdict(list)
    for row in rows:
        by_folder[row["folder"]].append(row["truth"] == row["got"])
    summary["by_folder"] = {k: ratio(sum(v), len(v)) for k, v in sorted(by_folder.items())}
    return summary, [r for r in rows if r["truth"] != r["got"]]


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--version", required=True)
    parser.add_argument("--set", choices=["tuning", "held_out"], default="tuning")
    parser.add_argument("--repeats", type=int, default=1)
    parser.add_argument("--workers", type=int, default=2)
    parser.add_argument("--quiet-misses", action="store_true", help="print totals only (held-out scores for the tuner)")
    parser.add_argument("--check", action="store_true", help="exit 1 if a target is missed")
    args = parser.parse_args()
    items = load_items(args.set)
    if not items:
        sys.exit(f"no items in answer_key/{args.set}")
    jobs = list(itertools.product(items, range(args.repeats)))
    with cf.ThreadPoolExecutor(args.workers) as pool:
        futures = {(i["item"], r): pool.submit(grade_once, i, args.version, r, args.set) for i, r in jobs}
        results = {key: f.result() for key, f in futures.items()}
    summary, misses = score(items, results, args.repeats, human_labels())
    print(json.dumps(summary, indent=1))
    if not args.quiet_misses:
        for miss in misses:
            print(f"\nMISS {miss['item']} / {miss['criterion_id']}: should be {miss['truth']}, got {miss['got']}"
                  f"\n  key:    {miss['because']}\n  grader: {miss['reason']}")
    record = {"version": args.version, "set": args.set, "at": time.strftime("%Y-%m-%dT%H:%M:%S"), **summary}
    with open(DATA / "grader_scores" / "history.jsonl", "a") as log:
        log.write(json.dumps(record) + "\n")
    (DATA / "grader_scores" / args.version / args.set / "misses.json").write_text(json.dumps(misses, indent=1))
    if args.check:
        missed = [k if summary[k] is not None else f"{k} (not measured)" for k, t in TARGETS.items()
                  if summary[k] is None or (summary[k] > t if k == "false_pass_rate" else summary[k] < t)]
        if missed:
            sys.exit("targets missed: " + ", ".join(missed))
        print("all targets met")


if __name__ == "__main__":
    main()
