"""Makes a copy of the prior-auth folder that denies where the original asks for more documents.

    make_strict.py SOURCE DEST

It changes only references/rubric.md, as that file describes under its strict mode: the Action column of the table, and
the steps below it, so that both say the same.
"""

import shutil
import sys
from pathlib import Path

RUBRIC = "references/rubric.md"
PENDING, DENY = "**PENDING**", "**DENY**"
ROWS = ("Provider NPI", "CPT/HCPCS codes", "ICD-10 codes", "NOT_MET")
STEPS = ("provider not verified", "codes invalid")
BOTH = "NOT_MET or INSUFFICIENT"
CHANGES = 8  # four rows, and four lines of the steps


def strict(text: str) -> str:
    """The rubric with the strict decisions. Raises ValueError if it isn't the one we know."""
    rules, heading, rest = text.partition("## Customizing")
    lines, changes = [], 0
    for line in rules.split("\n"):
        new = [line]
        if PENDING not in line:
            pass
        elif line.startswith("|"):
            if any(name in line for name in ROWS):
                new = [line.replace(PENDING, DENY)]
        elif any(name in line for name in STEPS):
            new = [line.split(PENDING)[0] + DENY]  # without the request for documents
        elif BOTH in line:
            new = [line.split(PENDING)[0].replace(BOTH, "NOT_MET") + DENY, line.replace(BOTH, "INSUFFICIENT")]
        changes += new != [line]
        lines += new
    if changes != CHANGES:
        raise ValueError(f"{changes} lines could be changed, not {CHANGES}")
    return "\n".join(lines) + heading + rest


def main():
    if len(sys.argv) != 3:
        sys.exit("Usage: make_strict.py SOURCE DEST")
    source, dest = map(Path, sys.argv[1:])
    if dest.exists():
        sys.exit(f"{dest} is already there. Nothing was changed.")
    try:
        text = strict((source / RUBRIC).read_text("utf-8"))
    except (OSError, ValueError) as error:
        sys.exit(f"This isn't the prior-auth folder with its original rubric ({RUBRIC}): {error}")
    shutil.copytree(source, dest)
    (dest / RUBRIC).write_text(text, "utf-8")


if __name__ == "__main__":
    main()
