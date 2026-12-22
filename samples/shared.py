"""What the make_data.py scripts share.

    make_data.py               writes the data in place, then checks it
    make_data.py --out DIR     writes it to DIR instead, in the same layout
    make_data.py --check DIR   only checks the data in DIR

The texts of a test (prompt, expected result, criteria) are written by hand in its case.yaml. For samples with
fake tools, the script fills in the `tools:` part and leaves the rest as it is.
"""

import argparse
import re
import sys
from pathlib import Path

import yaml


class TableDumper(yaml.SafeDumper):
    """Writes each table row on one line, unless it has lists in it, and never a reference to an earlier value."""

    def ignore_aliases(self, data):
        return True

    def row(self, data):
        flat = not any(isinstance(value, (dict, list)) for value in data.values())
        return self.represent_mapping("tag:yaml.org,2002:map", data, flow_style=flat)


TableDumper.add_representer(dict, TableDumper.row)


def main(sample: Path, make, check):
    """`make()` gives {path in the sample: text}. `check(root)` gives a sentence for each thing that is wrong."""
    parser = argparse.ArgumentParser(description="Makes and checks the made-up data of this sample.")
    parser.add_argument("--out", type=Path, default=sample)
    parser.add_argument("--check", type=Path)
    args = parser.parse_args()
    if not args.check:
        for name, text in make().items():
            path = args.out / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, "utf-8")
    if problems := list(check(args.check or args.out)):
        sys.exit("\n".join(problems))


def with_tools(case_yaml: Path, tools: dict) -> str:
    """The text of a case.yaml with this tool data."""
    data = yaml.dump({"tools": tools}, Dumper=TableDumper, sort_keys=False, allow_unicode=True, width=10_000)
    text, found = re.subn(r"^tools:.*\n(?: .*\n)*", lambda _: data, case_yaml.read_text("utf-8"), flags=re.MULTILINE)
    if found != 1:
        sys.exit(f"{case_yaml} needs one `tools:` line")
    return text


def tables(root: Path, case: str, server: str) -> dict:
    doc = yaml.safe_load((root / "cases" / case / "case.yaml").read_text("utf-8"))
    return doc["tools"][server]["tables"]
