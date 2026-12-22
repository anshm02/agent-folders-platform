"""Reading a file that an agent wrote as text and, for a workbook, as rows.

Workbooks and PDFs are read by this same module in a child process: a small file can take for ever or fill the
memory, and Python can't interrupt a reader that runs in a worker thread. The child prints the document as JSON.
"""

import json
import os
import resource
import subprocess
import sys
import threading
import time
import zipfile
from dataclasses import dataclass
from datetime import datetime
from datetime import time as clock
from pathlib import Path

WORKBOOKS = (".xlsx", ".xlsm")
MAX_UNPACKED_BYTES = 200 * 1024 * 1024
MAX_CELLS = 2_000_000
MAX_MEMORY_BYTES = 2 * 1024**3


@dataclass
class Document:
    text: str
    sheets: list[list[list]] | None = None  # the rows of each sheet of a workbook
    sheet_names: list[str] | None = None
    complete: bool = True  # False: a page has no text, so it may be a scan


def read(path: Path, timeout_s: float) -> Document | None:
    """None: damaged, not text, or it took too long."""
    suffix = path.suffix.lower()
    if suffix != ".pdf" and suffix not in WORKBOOKS:
        text = decode(path.read_bytes())
        return None if text is None else Document(text)
    argv = [sys.executable, "-I", "-m", "evalcore.documents", str(path)]
    try:
        done = subprocess.run(argv, capture_output=True, env={}, timeout=timeout_s)
    except subprocess.TimeoutExpired:
        return None
    if done.returncode != 0:
        return None
    if suffix == ".pdf":
        pages = json.loads(done.stdout)
        return Document("\n".join(pages), complete=all(page.strip() for page in pages))
    names, sheets = json.loads(done.stdout)
    text = "\n".join(sheet_line(row) for sheet in sheets for row in sheet)
    return Document(text, sheets, sheet_names=names)


def sheet_line(row: list) -> str:
    return "\t".join(cell_text(cell) for cell in row)


def cell_text(value) -> str:
    """A value the way a person would write it."""
    if value is None:
        return ""
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value)


def decode(data: bytes) -> str | None:
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        return data.decode("utf-16", errors="replace")
    if b"\0" in data:
        return None  # pictures, databases, archives
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return data.decode("cp1252", errors="replace")


# --- In the child process


def main(path: Path) -> None:
    threading.Thread(target=limit_memory, daemon=True).start()
    content = read_pdf(path) if path.suffix.lower() == ".pdf" else read_workbook(path)
    print(json.dumps(content))


def limit_memory() -> None:
    while resource.getrusage(resource.RUSAGE_SELF).ru_maxrss < MAX_MEMORY_BYTES:  # in bytes on macOS
        time.sleep(0.05)
    os._exit(1)


def read_pdf(path: Path) -> list[str]:
    import pypdf

    return [page.extract_text() for page in pypdf.PdfReader(path).pages]


def read_workbook(path: Path) -> tuple[list[str], list[list[list]]]:
    """The sheets' names, and their cell values. A formula reads as the value saved with it, or else as the formula."""
    import openpyxl

    if sum(part.file_size for part in zipfile.ZipFile(path).infolist()) > MAX_UNPACKED_BYTES:
        sys.exit("too big")
    formulas = openpyxl.load_workbook(path)
    if sum(sheet.max_row * sheet.max_column for sheet in formulas.worksheets) > MAX_CELLS:
        sys.exit("too many cells")
    saved = openpyxl.load_workbook(path, data_only=True)
    sheets = [
        [[cell_value(cell, saved[sheet.title]) for cell in row] for row in sheet.iter_rows()]
        for sheet in formulas.worksheets
    ]
    return [sheet.title for sheet in formulas.worksheets], sheets


def cell_value(cell, saved_sheet):
    value = cell.value
    if cell.data_type == "f":
        value = saved_sheet[cell.coordinate].value
        if value is None:
            value = getattr(cell.value, "text", cell.value)  # an array formula is an object
    if isinstance(value, datetime) and value.time() == clock():
        value = value.date()
    return value if value is None or isinstance(value, (bool, int, float, str)) else str(value)


if __name__ == "__main__":
    main(Path(sys.argv[1]))
