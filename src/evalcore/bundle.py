"""Everything that grading may look at, read from a stored run folder."""

import json
from dataclasses import dataclass, field
from pathlib import Path

from evalcore import documents, trace
from evalcore.documents import Document
from evalcore.trace import Trace

READ_TIMEOUT_S = 20  # for one workbook or PDF


@dataclass
class RunBundle:
    run_dir: Path
    case: dict
    trace: Trace
    files: dict[str, Path]  # what the run created or changed, by path in the workspace
    tool_calls: list[dict]  # the log of the fake tools
    skipped: dict[str, int] = field(default_factory=dict)  # files that were too large to keep: path and bytes
    _documents: dict = field(default_factory=dict, repr=False)

    @property
    def cwd(self) -> str | None:
        """The workspace's path during the run."""
        rows, _ = trace.read_rows(self.run_dir / "raw.jsonl")
        return next((row["cwd"] for row in rows if isinstance(row.get("cwd"), str)), None)

    def document(self, name: str) -> Document | None:
        """A file's contents, or None if it is missing, damaged, not text or takes too long to read."""
        if name not in self.files:
            return None
        if name not in self._documents:
            self._documents[name] = documents.read(self.files[name], READ_TIMEOUT_S)
        return self._documents[name]

    def file_text(self, name: str) -> str | None:
        document = self.document(name)
        return document.text if document else None

    def outputs_text(self) -> str:
        """The final answer, then every readable file under a header."""
        parts = [self.trace.final_text]
        for name in sorted(self.files):
            text = self.file_text(name)
            if text is not None:
                parts.append(f"=== {name} ===\n{text}")
        return "\n\n".join(parts)


class CannotCheck(Exception):
    """A rule can't be decided on this run. The message is the reason."""


def load(run_dir, case: dict, stages: list[dict] | None = None) -> RunBundle:
    run_dir = Path(run_dir)
    tool_calls, _ = trace.read_rows(run_dir / "tool_calls.jsonl")
    steps = trace.parse(run_dir, stages)
    return RunBundle(run_dir, case, steps, output_files(run_dir), tool_calls, read_skipped(run_dir))


def output_files(run_dir: Path) -> dict[str, Path]:
    """What the run created or changed, by path in the workspace."""
    after = run_dir / "after"
    return {
        path.relative_to(after).as_posix(): path
        for path in sorted(after.rglob("*"))
        if path.is_file() and not path.is_symlink()  # a link may lead anywhere
    }


def read_skipped(run_dir: Path) -> dict[str, int]:
    """What `skipped.json` lists, as far as it can be read."""
    try:
        entries = json.loads((run_dir / "skipped.json").read_text())
        return {str(entry["path"]): int(entry["bytes"]) for entry in entries}
    except (FileNotFoundError, ValueError, TypeError, KeyError):
        return {}
