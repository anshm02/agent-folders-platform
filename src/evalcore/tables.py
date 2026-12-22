"""Reading structured output files: the fields of a JSON file, and the rows of a CSV, TSV, JSON or Excel table.

A file that leaves open what it means (a repeated key, two columns with one name, a row with too many cells)
can't be checked. Rows and fields keep the way they are written in the file, so that a rule can quote them.
"""

import csv
import io
import json
import re
from pathlib import PurePosixPath

from evalcore.bundle import CannotCheck
from evalcore.documents import WORKBOOKS, cell_text, sheet_line
from evalcore.matching import is_blank, json_text, listed, matching


def only_text(glob: str, bundle) -> tuple[str, str]:
    """The name and text of the one output file that a rule is about."""
    names = matching(glob, bundle.files)
    if not names:
        raise CannotCheck(f"No readable file that matches {glob} was created or changed.")
    if len(names) > 1:
        raise CannotCheck(f"Several files match {glob}, so it isn't clear which one to check: {listed(names)}.")
    text = bundle.file_text(names[0])
    if text is None:
        raise CannotCheck(f"{names[0]} can't be read.")
    return names[0], text


# --- JSON fields


MISSING = object()
FIELD_PART = r"[^.\[\]]+|\[(?:\*|\d+)\]"


def parse_json(name: str, text: str):
    def no_repeats(pairs):
        if len(dict(pairs)) != len(pairs):
            raise ValueError("a key is repeated")
        return dict(pairs)

    try:
        return json.loads(text, object_pairs_hook=no_repeats)
    except ValueError as error:
        raise CannotCheck(f"{name} is not valid JSON: {error}.") from error


def values_at(data, path: str) -> list[tuple[str, object]]:
    """The values that `a.b[0].c` or `a[*].b` names, each with its own path. Those not there are MISSING."""
    if not re.fullmatch(rf"(?:{FIELD_PART})(?:\.[^.\[\]]+|\[(?:\*|\d+)\])*", path):
        raise CannotCheck(f"{path!r} is not a field path like a.b[0].c or a[*].b.")
    found = [("", data)]
    for part in re.findall(FIELD_PART, path):
        found = [child for label, value in found for child in children(label, value, part)]
    return found


def children(label: str, value, part: str) -> list[tuple[str, object]]:
    if not part.startswith("["):
        label = f"{label}.{part}" if label else part
        return [(label, value.get(part, MISSING) if isinstance(value, dict) else MISSING)]
    if not isinstance(value, list):
        return [(label + part, MISSING)]
    if part == "[*]" and not value:
        raise CannotCheck(f"{label or 'The list'} is empty, so there is nothing to check.")
    if part == "[*]":
        return [(f"{label}[{i}]", item) for i, item in enumerate(value)]
    i = int(part[1:-1])
    return [(label + part, value[i] if i < len(value) else MISSING)]


def field_forms(label: str, value) -> list[str]:
    """How the field may be written in its file: with its key if it has one."""
    values = [json_text(value), json.dumps(value)]
    key = re.search(r"[^.\[\]]+$", label)
    return [f'"{key[0]}":{space}{v}' for v in values for space in (" ", "")] if key else values


# --- Tables


DELIMITERS = {".csv": ",", ".tsv": "\t"}
WRITTEN = object()  # the key under which a row keeps its own line in the file


def read_table(glob: str, wanted: list[str], bundle) -> tuple[str, str, list[dict]]:
    """The file, its text, and its rows with the wanted columns by name. An empty table has no rows."""
    name, body = only_text(glob, bundle)
    sheets = read_sheets(name, body, bundle)
    names = [column_name(column) for column in wanted]
    fitting = [sheet for sheet in sheets if sheet and set(names) <= {column_name(cell) for cell in sheet[0]}]
    if len(fitting) > 1:
        raise CannotCheck(f"{name} has several sheets with these columns, so it isn't clear which one to check.")
    sheet = next(iter(fitting or [s for s in sheets if len(s) > 1] or [s for s in sheets if s]), None)
    if sheet is None:
        return name, body, []
    header = [column_name(cell) for cell in sheet[0]]
    places = {}
    for column, normalised in zip(wanted, names, strict=True):
        if header.count(normalised) != 1:
            problem = "several columns" if normalised in header else "no column"
            raise CannotCheck(f"{name} has {problem} {column!r}. It has: {listed(map(cell_text, sheet[0]))}.")
        places[column] = header.index(normalised)
    rows = []
    for number, cells in enumerate(sheet[1:], 1):
        if not all(is_blank(cell) for cell in cells[len(header) :]):
            raise CannotCheck(f"{name}: row {number} has more cells than the header, so its columns are unclear.")
        row = {column: cells[i] if i < len(cells) else None for column, i in places.items()}
        rows.append({**row, WRITTEN: written_row(name, sheet[0], cells)})
    return name, body, rows


def written_row(name: str, header: list, cells: list) -> str:
    """The row as its file has it, unless the file uses another layout."""
    suffix = PurePosixPath(name).suffix.lower()
    if suffix in WORKBOOKS:
        return sheet_line(cells)
    if suffix == ".json":
        return json_text(dict(zip(header, cells, strict=True)))
    line = io.StringIO()
    csv.writer(line, delimiter=DELIMITERS[suffix], lineterminator="").writerow(cells)
    return line.getvalue()


def read_sheets(name: str, body: str, bundle) -> list[list[list]]:
    """Every sheet as rows of cells, the header first, without blank rows."""
    suffix = PurePosixPath(name).suffix.lower()
    if suffix == ".json":
        data = parse_json(name, body)
        if not isinstance(data, list) or not all(isinstance(row, dict) for row in data):
            raise CannotCheck(f"{name} is not a list of rows.")
        header = list(dict.fromkeys(column for row in data for column in row))
        return [[header, *([row.get(column) for column in header] for row in data)]] if data else []
    if suffix in DELIMITERS:
        try:
            sheets = [csv_rows(body, suffix, strict=True)]
        except csv.Error as error:
            raise CannotCheck(f"{name} is not a valid table: {error}.") from error
    elif suffix in WORKBOOKS:
        sheets = bundle.document(name).sheets
    else:
        raise CannotCheck(f"{name} is not a table: use CSV, TSV, JSON or XLSX.")
    return [[row for row in sheet if not all(is_blank(cell) for cell in row)] for sheet in sheets]


def csv_rows(body: str, suffix: str, strict: bool = False) -> list[list[str]]:
    return list(csv.reader(io.StringIO(body, newline=""), delimiter=DELIMITERS[suffix], strict=strict))


def column_name(cell) -> str:
    """`Security ID` and `security_id` are the same column."""
    return re.sub(r"[\W_]+", "_", cell_text(cell).casefold()).strip("_")


def separate_cells(name: str, body: str) -> str:
    """One value per line, so that the comma in 500,250 doesn't join two values."""
    suffix = PurePosixPath(name).suffix.lower()
    try:
        if suffix in DELIMITERS:
            return "\n".join(cell for row in csv_rows(body, suffix) for cell in row)
        if suffix == ".json":
            return json.dumps(json.loads(body), indent=0, ensure_ascii=False)
    except csv.Error:
        return ""
    except ValueError:
        pass  # not JSON after all: read it as text
    return body
