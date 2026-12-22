"""bundle: everything that grading may look at, read from a stored run folder."""

import pytest
from run_dirs import built, call, make_run, pdf, xlsx

CASE = {"id": "five-breaks", "title": "Five planted breaks", "criteria": []}
PNG = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\xff\xfe\x00\x01"


@pytest.fixture
def load(tmp_path):
    def build(*calls, stages=None, **kwargs):
        return built("evalcore.bundle").load(make_run(tmp_path / "run", *calls, **kwargs), CASE, stages=stages)

    return build


def test_a_bundle_holds_the_run_the_case_and_the_parsed_trace(load, tmp_path):
    stages = [{"id": "pull", "title": "Pull balances", "match": {"tools": ["mcp__internal-gl__*"]}}]

    bundle = load(call("mcp__internal-gl__get_balances", date="2026-05-05"), final="Two breaks.", stages=stages)

    assert bundle.run_dir == tmp_path / "run"
    assert bundle.case == CASE
    assert bundle.trace.final_text == "Two breaks."
    assert [(s.kind, s.stage) for s in bundle.trace.steps if s.kind == "tool"] == [("tool", "pull")]


def test_tool_calls_are_the_rows_of_the_fake_tool_log(load):
    bundle = load(call("mcp__internal-gl__get_balances", date="2026-05-05"), call("Bash", command="ls"))

    assert [(c["server"], c["tool"], c["arguments"]) for c in bundle.tool_calls] == [
        ("internal-gl", "get_balances", {"date": "2026-05-05"})
    ]


def test_files_are_the_created_and_changed_ones_by_relative_path(load):
    bundle = load(
        before={"inputs/a.txt": "same", "models/c.sql": "old"},
        work={"inputs/a.txt": "same", "models/c.sql": "new", "out/deep/r.md": "made"},
    )

    assert sorted(bundle.files) == ["models/c.sql", "out/deep/r.md"]
    assert bundle.files["models/c.sql"].read_text() == "new"


def test_a_run_folder_with_only_the_log_still_loads(tmp_path):
    run = make_run(tmp_path / "full", final="Hello.")
    bare = tmp_path / "bare"
    bare.mkdir()
    (bare / "raw.jsonl").write_bytes((run / "raw.jsonl").read_bytes())

    bundle = built("evalcore.bundle").load(bare, CASE)

    assert (bundle.trace.final_text, bundle.files, bundle.tool_calls) == ("Hello.", {}, [])


def test_text_files_are_read_as_utf8(load):
    assert load(work={"out/r.md": "Café — 10 €\n"}).file_text("out/r.md") == "Café — 10 €\n"


def test_a_missing_file_has_no_text(load):
    assert load(work={"out/r.md": "x"}).file_text("out/other.md") is None


def test_pictures_and_broken_office_files_have_no_text(load):
    bundle = load(work={"out/chart.png": PNG, "out/bad.xlsx": b"not a workbook", "out/bad.pdf": b"not a pdf"})

    assert [bundle.file_text(name) for name in ("out/chart.png", "out/bad.xlsx", "out/bad.pdf")] == [None] * 3


def test_a_workbook_reads_as_tabbed_rows_of_every_sheet(load):
    book = xlsx({"Breaks": [["security_id", "delta"], ["SEC-1", 12.5]], "Notes": [["owner", "Ada"]]})

    lines = load(work={"out/r.xlsx": book}).file_text("out/r.xlsx").splitlines()

    assert lines.index("security_id\tdelta") < lines.index("SEC-1\t12.5") < lines.index("owner\tAda")


def test_a_formula_reads_as_its_computed_value_or_else_as_the_formula(load):
    book = xlsx({"Totals": [["fx", 10], ["fee", 20], ["sum", "=SUM(B1:B2)"], ["max", "=MAX(B1:B2)"]]}, {"B3": 30})

    lines = load(work={"out/r.xlsx": book}).file_text("out/r.xlsx").splitlines()

    assert "sum\t30" in lines
    assert "max\t=MAX(B1:B2)" in lines


def test_a_pdf_reads_as_its_text(load):
    text = load(work={"out/letter.pdf": pdf("Dear Dr. Example", "Authorization PA-1")}).file_text("out/letter.pdf")

    assert "Dear Dr. Example" in text and "Authorization PA-1" in text


def test_outputs_text_is_the_answer_and_every_readable_file_under_a_header(load):
    text = load(
        final="Two breaks found.",
        before={"inputs/untouched.txt": "not an output"},
        work={
            "inputs/untouched.txt": "not an output",
            "out/a.md": "Alpha body",
            "out/b.xlsx": xlsx({"S": [["beta", 1]]}),
            "out/chart.png": PNG,
        },
    ).outputs_text()

    lines = text.splitlines()
    header_a = next(i for i, line in enumerate(lines) if "out/a.md" in line)
    header_b = next(i for i, line in enumerate(lines) if "out/b.xlsx" in line)
    assert lines.index("Two breaks found.") < min(header_a, header_b)
    assert header_a < lines.index("Alpha body")
    assert header_b < lines.index("beta\t1")
    assert "not an output" not in text
