"""Everything that grading may look at, read from a stored run folder."""

import io
import zipfile
from dataclasses import dataclass, field
from datetime import datetime, time
from pathlib import Path

import openpyxl
import pypdf

from evalcore import trace
from evalcore.trace import Trace

WORKBOOKS = (".xlsx", ".xlsm")
# Agents write these files, so a small one may unpack to something huge.
MAX_UNPACKED_BYTES = 200 * 1024 * 1024
MAX_CELLS = 2_000_000


@dataclass
class RunBundle:
    run_dir: Path
    case: dict
    trace: Trace
    files: dict[str, Path]  # what the run created or changed, by path in the workspace
    tool_calls: list[dict]  # the log of the fake tools
    _texts: dict = field(default_factory=dict, repr=False)

    @property
    def cwd(self) -> str | None:
        """The workspace's path during the run."""
        rows, _ = trace.read_rows(self.run_dir / "raw.jsonl")
        return next((row["cwd"] for row in rows if isinstance(row.get("cwd"), str)), None)

    def file_text(self, name: str) -> str | None:
        """A file as text, or None if it is missing, damaged or not text."""
        if name not in self.files:
            return None
        if name not in self._texts:
            self._texts[name] = _read_text(self.files[name])
        return self._texts[name]

    def sheets(self, name: str) -> dict[str, list[list]] | None:
        """The rows of each sheet of a workbook, or None if it can't be read."""
        return _read_workbook(self.files[name]) if name in self.files else None

    def outputs_text(self) -> str:
        """The final answer, then every readable file under a header."""
        parts = [self.trace.final_text]
        for name in sorted(self.files):
            text = self.file_text(name)
            if text is not None:
                parts.append(f"=== {name} ===\n{text}")
        return "\n\n".join(parts)


def load(run_dir, case: dict, stages: list[dict] | None = None) -> RunBundle:
    run_dir = Path(run_dir)
    after = run_dir / "after"
    files = {
        path.relative_to(after).as_posix(): path
        for path in sorted(after.rglob("*"))
        if path.is_file() and not path.is_symlink()  # a link may lead anywhere
    }
    tool_calls, _ = trace.read_rows(run_dir / "tool_calls.jsonl")
    return RunBundle(run_dir, case, trace.parse(run_dir, stages), files, tool_calls)


def _read_text(path: Path) -> str | None:
    suffix = path.suffix.lower()
    if suffix in WORKBOOKS:
        sheets = _read_workbook(path)
        if sheets is None:
            return None
        rows = [row for sheet in sheets.values() for row in sheet]
        return "\n".join("\t".join(cell_text(cell) for cell in row) for row in rows)
    if suffix == ".pdf":
        try:
            return "\n".join(page.extract_text() for page in pypdf.PdfReader(path).pages)
        except Exception:  # pypdf raises all kinds of errors on damaged files
            return None
    return _decode(path.read_bytes())


def _decode(data: bytes) -> str | None:
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        return data.decode("utf-16", errors="replace")
    if b"\0" in data:
        return None  # pictures, databases, archives
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return data.decode("cp1252", errors="replace")


def _read_workbook(path: Path) -> dict[str, list[list]] | None:
    """Cell values by sheet. A formula reads as the value saved with it, or else as the formula."""
    try:
        data = path.read_bytes()
        if sum(part.file_size for part in zipfile.ZipFile(io.BytesIO(data)).infolist()) > MAX_UNPACKED_BYTES:
            return None
        formulas = openpyxl.load_workbook(io.BytesIO(data))
        if sum(sheet.max_row * sheet.max_column for sheet in formulas.worksheets) > MAX_CELLS:
            return None
        saved = openpyxl.load_workbook(io.BytesIO(data), data_only=True)
        return {
            sheet.title: [[_cell_value(cell, saved[sheet.title]) for cell in row] for row in sheet.iter_rows()]
            for sheet in formulas.worksheets
        }
    except Exception:  # openpyxl raises all kinds of errors on damaged files
        return None


def _cell_value(cell, saved_sheet):
    if cell.data_type != "f":
        return cell.value
    saved = saved_sheet[cell.coordinate].value
    formula = getattr(cell.value, "text", cell.value)  # an array formula is an object
    return formula if saved is None else saved


def cell_text(value) -> str:
    """A cell of a table the way a person would write it."""
    if value is None:
        return ""
    if isinstance(value, datetime) and value.time() == time():
        return value.date().isoformat()
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value)
