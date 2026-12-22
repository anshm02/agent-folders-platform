#!/usr/bin/env python3
"""Builds the run copies of the answer key from their base runs.

  uv run python answer_key/make_items.py [item ...]         build all items, or only these
  uv run python answer_key/make_items.py --count ITEM       show where the old texts of one item's edits are

What to build stands in answer_key/<half>/recipes.yaml: a list of
  item     neutral name, such as k017
  base     run directory under data/
  source   good | broken | planted
  note     what is special about it
  labels   {criterion id: [verdict, because]}
  edits    for planted items: a list of
             old, new   text to replace. A text of several lines is also found in numbered listings of a file.
             in         "all" (default), "files" (files and steps, not the final answer) or "final" (the final answer)
             found      how often the old text is there: {steps: n, final: n, <file>: n}. Any other count is an error.
           or {file: path, new: text} to add a file that wasn't there, or {cells: path, old, new, found} for a workbook.
Each item goes to data/answer_key/<half>/<item>/, its label file to answer_key/<half>/<item>.json, and the list for the
blind second pass to answer_key/blind.json. An unchanged run keeps its run id. An edited one gets a new id everywhere,
so that a review of the original run never overrules its labels.
"""
import argparse
import hashlib
import io
import json
import pathlib
import re
import shutil
import sys
import tarfile
import zipfile

import yaml

ROOT = pathlib.Path(__file__).resolve().parents[1]
KEY, DATA = ROOT / "answer_key", ROOT / "data"
HALVES = ("tuning", "held_out")
MIN_LINE = 25  # a line of an old text at least this long must be gone after the edit


def escaped(text):
    """The text as it is, and as it looks inside JSON, up to JSON inside JSON."""
    found = [text]
    for _ in range(2):
        found += [json.dumps(f, ensure_ascii=a)[1:-1] for f in list(found) for a in (False, True)]
    return found


def swap(text, old, new):
    """(text with old replaced by new, how often). Each form of old becomes the same form of new."""
    pairs = dict(reversed(list(zip(escaped(old), escaped(new)))))
    pattern = "|".join(re.escape(form) for form in sorted(pairs, key=len, reverse=True))
    text, count = re.subn(pattern, lambda match: pairs[match[0]], text)
    lines_old, lines_new = old.split("\n"), new.split("\n")
    if count == 0 and len(lines_old) == len(lines_new) > 1:  # a listing with a number before each line
        pattern = r"(\n *\d+[\t→])".join(re.escape(line) for line in lines_old)
        text, count = re.subn(
            pattern, lambda m: lines_new[0] + "".join(g + n for g, n in zip(m.groups(), lines_new[1:])), text)
    return text, count


def walk(value, change):
    if isinstance(value, str):
        return change(value)
    if isinstance(value, list):
        return [walk(v, change) for v in value]
    if isinstance(value, dict):
        return {k: walk(v, change) for k, v in value.items()}
    return value


def final_rows(rows):
    """Where the final answer is: {(row index, block index)}; the block is None for the result row."""
    places, result = set(), next((r.get("result") for r in reversed(rows) if r.get("type") == "result"), None)
    for i, row in enumerate(rows):
        if row.get("type") == "result":
            places.add((i, None))
        elif row.get("type") == "assistant" and not row.get("parent_tool_use_id"):
            for j, block in enumerate(row["message"]["content"]):
                if block.get("type") == "text" and result and block["text"].strip() == result.strip():
                    places.add((i, j))
    if len(places) < 2:
        raise SystemExit("the final answer isn't both in the last message and in the result")
    return places


class Run:
    """One run in memory: its log, the files it left and its workspace archive."""

    def __init__(self, base):
        self.base = base
        self.rows = [json.loads(line) for line in (base / "raw.jsonl").read_text("utf-8").splitlines() if line.strip()]
        self.after = {p.relative_to(base / "after").as_posix(): p.read_bytes()
                      for p in sorted((base / "after").rglob("*")) if p.is_file() and not p.is_symlink()}
        self.changed = {}
        self.finals = final_rows(self.rows)

    def in_steps(self, old, new):
        total = 0

        def change(text):
            nonlocal total
            text, n = swap(text, old, new)
            total += n
            return text

        for i, row in enumerate(self.rows):
            if row.get("type") == "result":
                continue
            if row.get("type") == "assistant":
                blocks = row["message"]["content"]
                row["message"]["content"] = [b if (i, j) in self.finals else walk(b, change)
                                             for j, b in enumerate(blocks)]
                rest = {k: v for k, v in row.items() if k != "message"}
                kept = total
                row.update(walk(rest, change))  # copies of the call's input
                total = kept
            elif row.get("type") == "user":
                kept_result = row.pop("tool_use_result", None)
                self.rows[i] = row = walk(row, change)
                kept = total
                if kept_result is not None:
                    row["tool_use_result"] = walk(kept_result, change)
                total = kept
        return total

    def in_final(self, old, new):
        total = 0
        for i, j in sorted(self.finals, key=str):
            row = self.rows[i]
            if j is None:
                row["result"], total = swap(row["result"], old, new)
            else:
                block = row["message"]["content"][j]
                block["text"], _ = swap(block["text"], old, new)
        return total

    def in_files(self, old, new):
        found = {}
        for name, data in self.after.items():
            try:
                text = data.decode("utf-8")
            except UnicodeDecodeError:
                continue
            text, n = swap(text, old, new)
            if n:
                found[name] = n
                self.after[name] = self.changed[name] = text.encode("utf-8")
        return found

    def in_cells(self, name, old, new):
        """A workbook is a zip file with its texts in XML; the parts that don't change stay as they are."""
        def xml(text):
            return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")

        count, out = 0, io.BytesIO()
        with zipfile.ZipFile(io.BytesIO(self.after[name])) as source, zipfile.ZipFile(out, "w") as dest:
            for info in source.infolist():
                data = source.read(info)
                if info.filename.endswith(".xml"):
                    text = data.decode("utf-8")
                    count += text.count(xml(old))
                    data = text.replace(xml(old), xml(new)).encode("utf-8")
                dest.writestr(info, data, zipfile.ZIP_DEFLATED)
        self.after[name] = self.changed[name] = out.getvalue()
        return count

    def everything(self):
        """Every text of the run by place, for the last look."""
        texts = {"steps and final answer": "\n".join(json.dumps(r, ensure_ascii=False) for r in self.rows)}
        for name, data in self.after.items():
            texts[name] = data.decode("utf-8", "replace")
            if name.endswith(".xlsx"):
                with zipfile.ZipFile(io.BytesIO(data)) as book:
                    texts[name] = "\n".join(book.read(i).decode("utf-8", "replace") for i in book.infolist())
        return texts


def apply(run, edit):
    """The counts of one edit, by place."""
    where = edit.get("in", "all")
    if "cells" in edit:
        return {edit["cells"]: run.in_cells(edit["cells"], edit["old"], edit["new"])}
    if "file" in edit:
        if edit["file"] in run.after:
            raise SystemExit(f"{edit['file']} is there already")
        run.after[edit["file"]] = run.changed[edit["file"]] = edit["new"].encode("utf-8")
        return {}
    found = {}
    if where in ("all", "files"):
        found |= {"steps": run.in_steps(edit["old"], edit["new"])} | run.in_files(edit["old"], edit["new"])
    if where in ("all", "final"):
        found["final"] = run.in_final(edit["old"], edit["new"])
    return {place: n for place, n in found.items() if n}


def leftovers(run, edits):
    """Old texts that are still somewhere although an edit of all places should have removed them."""
    left, news = [], "\n".join(e["new"] for e in edits)
    texts = run.everything()
    for edit in edits:
        if "old" not in edit or edit.get("in", "all") != "all" or edit.get("may_stay"):
            continue
        for line in {edit["old"], *(part.strip() for part in edit["old"].split("\n") if len(part) >= MIN_LINE)}:
            if line in news:
                continue
            left += [f"{line[:70]!r} is still in {place}" for place, text in texts.items()
                     if any(form in text for form in escaped(line))]
    return left


def write_tar(source, dest, changed, swap_id):
    done = set()
    with tarfile.open(source) as old, tarfile.open(dest, "w") as new:
        for member in old:
            name = member.name.removeprefix("./")
            data = old.extractfile(member).read() if member.isreg() else None
            if data is not None:
                if name in changed:
                    data = changed[name]
                    done.add(name)
                data = swap_id(name, data)
                member.size = len(data)
            new.addfile(member, io.BytesIO(data) if data is not None else None)
        for name in sorted(set(changed) - done):
            member = tarfile.TarInfo("./" + name)
            member.size, member.mode = len(changed[name]), 0o644
            member.mtime = max(m.mtime for m in old.getmembers())
            new.addfile(member, io.BytesIO(changed[name]))


def build(recipe, half, count_only=False):
    base, item = DATA / recipe["base"], recipe["item"]
    run, edits, old_id = Run(base), recipe.get("edits", []), base.name
    if bool(edits) != (recipe["source"] == "planted"):
        raise SystemExit(f"{item}: only planted items have edits")
    for number, edit in enumerate(edits, 1):
        found = apply(run, edit)
        if count_only:
            print(item, number, json.dumps(found))
        elif found != edit.get("found", {}):
            raise SystemExit(f"{item}, edit {number}: found {json.dumps(found)}, expected {edit.get('found')}")
    if left := leftovers(run, edits):
        print("\n".join(f"{item}: {line}" for line in left))
        if not count_only:
            raise SystemExit(1)
    if count_only:
        return None

    new_id = hashlib.sha256(f"{old_id} {item}".encode()).hexdigest()[:32] if edits else old_id

    def swap_id(name, data):
        return data if name.endswith((".duckdb", ".xlsx", ".pdf")) else data.replace(old_id.encode(), new_id.encode())

    dest = DATA / "answer_key" / half / item
    if dest.exists():
        shutil.rmtree(dest)
    dest.mkdir(parents=True)
    raw = "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in run.rows) if edits else \
        (base / "raw.jsonl").read_text("utf-8")
    (dest / "raw.jsonl").write_text(raw.replace(old_id, new_id), "utf-8")
    for path in sorted(base.iterdir()):
        if path.is_file() and path.name not in ("raw.jsonl", "workspace.tar"):
            (dest / path.name).write_bytes(swap_id(path.name, path.read_bytes()))
        elif path.is_dir() and path.name != "after":
            shutil.copytree(path, dest / path.name)
    for name, data in run.after.items():
        (dest / "after" / name).parent.mkdir(parents=True, exist_ok=True)
        (dest / "after" / name).write_bytes(swap_id(name, data))
    if (base / "workspace.tar").exists():
        write_tar(base / "workspace.tar", dest / "workspace.tar", run.changed, swap_id)

    meta = json.loads((base / "meta.json").read_text())
    return {
        "run_id": new_id, "folder": meta["folder"], "case": meta["case"], "source": recipe["source"],
        "base": old_id, "note": recipe["note"],
        "labels": [{"criterion_id": criterion, "verdict": verdict, "because": because}
                   for criterion, (verdict, because) in recipe["labels"].items()],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("items", nargs="*")
    parser.add_argument("--count", action="store_true")
    args = parser.parse_args()
    blind = []
    for half in HALVES:
        path = KEY / half / "recipes.yaml"
        for recipe in yaml.safe_load(path.read_text("utf-8")) if path.exists() else []:
            if not args.items or recipe["item"] in args.items:
                label = build(recipe, half, args.count)
                if label:
                    text = json.dumps(label, indent=1, ensure_ascii=False)
                    (KEY / half / f"{recipe['item']}.json").write_text(text + "\n", "utf-8")
            meta = json.loads((DATA / recipe["base"] / "meta.json").read_text())
            blind.append({"item": recipe["item"], "half": half, "folder": meta["folder"], "case": meta["case"],
                          "criteria": sorted(recipe["labels"])})
    if not args.count:
        blind.sort(key=lambda entry: entry["item"])
        (KEY / "blind.json").write_text(json.dumps(blind, indent=1) + "\n", "utf-8")
        print(f"{len(args.items) or len(blind)} items built")


if __name__ == "__main__":
    sys.exit(main())
