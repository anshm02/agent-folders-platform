"""make_strict.py: the prior-auth folder with the stricter decisions that its own rubric describes.

The folder is licensed for local use. It isn't in git, so these tests quote only a few words of it.
"""

import difflib
import os
import shutil
import subprocess
import sys

import pytest
from samples_kit import REPO, SAMPLES, folder_of

from evalcore import folders

SCRIPT = SAMPLES / "prior-auth" / "make_strict.py"
RUBRIC = "references/rubric.md"
LENIENT, STRICT = "**PENDING**", "**DENY**"


def make_strict(source, dest):
    if not SCRIPT.is_file():
        pytest.fail(f"{SCRIPT.relative_to(REPO)} isn't there yet", pytrace=False)
    done = subprocess.run(
        [sys.executable, str(SCRIPT), str(source), str(dest)], capture_output=True, text=True, timeout=60
    )
    return done.returncode, done.stdout + done.stderr


@pytest.fixture
def original(tmp_path):
    """A copy, so that a bug in the script can't harm the real folder."""
    source = folder_of("prior-auth")
    shutil.copytree(source, tmp_path / "original")
    return tmp_path / "original"


@pytest.fixture
def strict(original, tmp_path):
    before = folders.hash_folder(original)
    code, said = make_strict(original, tmp_path / "strict")
    assert code == 0, said
    assert folders.hash_folder(original) == before, "the original was changed"
    return tmp_path / "strict"


def edits(original, strict):
    """The changed lines, as (old, new)."""
    old, new = ((root / RUBRIC).read_text("utf-8").splitlines() for root in (original, strict))
    changes = [op for op in difflib.SequenceMatcher(None, old, new, autojunk=False).get_opcodes() if op[0] != "equal"]
    return [(old[a:b], new[c:d]) for _, a, b, c, d in changes]


def row_of(root, *words):
    rows = [line for line in (root / RUBRIC).read_text("utf-8").splitlines() if line.startswith("|")]
    (row,) = [row for row in rows if all(word in row for word in words)]
    return [cell.strip() for cell in row.strip("|").split("|")]


def rules_section(root):
    text = (root / RUBRIC).read_text("utf-8")
    return text.split("## How to Apply These Rules")[1].split("\n## ")[0]


def test_only_the_rubric_changes(original, strict):
    assert folders.files(strict) == folders.files(original)
    changed = [n for n in folders.files(original) if (original / n).read_bytes() != (strict / n).read_bytes()]
    assert changed == [RUBRIC]


@pytest.mark.parametrize("check", [("Provider NPI",), ("CPT/HCPCS codes",), ("ICD-10 codes",), ("NOT_MET",)], ids=str)
def test_the_table_denies_what_the_rubric_says_it_can(check, original, strict):
    before, after = row_of(original, *check), row_of(strict, *check)
    assert LENIENT in before[2]
    assert after == [before[0], before[1], STRICT, before[3]]


@pytest.mark.parametrize("check", [("Coverage policy",), ("INSUFFICIENT",), ("Unclear",), ("**MET**",)], ids=str)
def test_the_other_rows_stay_as_they_are(check, original, strict):
    assert row_of(strict, *check) == row_of(original, *check)


def test_the_steps_agree_with_the_table(strict):
    """Steps that still said PENDING would leave it open which one counts."""
    for line in rules_section(strict).splitlines():
        if "not verified" in line or "codes invalid" in line:
            assert "DENY" in line and "PENDING" not in line, line
        elif "NOT_MET" in line:
            assert "NOT_MET" in line.split("DENY")[0], line
            assert "PENDING" not in line or "INSUFFICIENT" in line, line
        elif "INSUFFICIENT" in line:
            assert "PENDING" in line and "DENY" not in line, line
    assert "DENY" in rules_section(strict)
    assert "INSUFFICIENT" in rules_section(strict)


def test_nothing_else_in_the_rubric_changes(original, strict):
    for old, new in edits(original, strict):
        assert old, new
        assert all("PENDING" in line for line in old), old
        assert any("DENY" in line for line in new), new
    text, was = ((root / RUBRIC).read_text("utf-8") for root in (strict, original))
    for heading in ("## Customizing This Rubric", "## Override Rules"):
        assert text.split(heading)[1] == was.split(heading)[1]


def test_an_already_strict_folder_is_refused(strict, tmp_path):
    code, said = make_strict(strict, tmp_path / "again")
    assert code != 0
    assert "rubric" in said.lower()
    assert not (tmp_path / "again").exists()


@pytest.mark.parametrize("kind", ["no rubric", "another rubric"])
def test_a_folder_that_it_does_not_know_is_refused(kind, tmp_path):
    source = tmp_path / "other"
    (source / "references").mkdir(parents=True)
    (source / "SKILL.md").write_text("---\nname: other\n---\nOther rules.\n")
    if kind == "another rubric":
        (source / RUBRIC).write_text("| What | Action |\n|---|---|\n| Provider NPI not verified | **PENDING** |\n")
    before = folders.hash_folder(source)
    code, said = make_strict(source, tmp_path / "strict")
    assert code != 0
    assert "rubric" in said.lower()
    assert "Traceback" not in said
    assert not (tmp_path / "strict").exists()
    assert folders.hash_folder(source) == before


def test_an_existing_folder_is_not_overwritten(original, tmp_path):
    (tmp_path / "strict").mkdir()
    (tmp_path / "strict" / "mine.txt").write_text("keep")
    code, _ = make_strict(original, tmp_path / "strict")
    assert code != 0
    assert [p.name for p in (tmp_path / "strict").iterdir()] == ["mine.txt"]


@pytest.mark.parametrize("way", ["by its own path", "through a link"])
def test_a_place_in_the_repo_that_git_would_pick_up_is_refused(way, original, tmp_path):
    """The folder is licensed for local use, so no copy may end up where it can be committed."""
    name = f"strict-check-{os.getpid()}"
    real = SAMPLES / "prior-auth" / name
    assert not real.exists()
    (tmp_path / "link").symlink_to(SAMPLES / "prior-auth")
    try:
        code, said = make_strict(original, real if way == "by its own path" else tmp_path / "link" / name)
        assert code != 0
        assert "git" in said.lower() and "Traceback" not in said
        assert not real.exists()
    finally:
        shutil.rmtree(real, ignore_errors=True)


def test_a_place_in_the_repo_that_git_ignores_is_fine(original):
    data = REPO / "data"
    was_there = data.exists()
    dest = data / f"strict-check-{os.getpid()}"
    assert not dest.exists()
    try:
        code, said = make_strict(original, dest)
        assert code == 0, said
        assert (dest / RUBRIC).is_file()
    finally:
        shutil.rmtree(dest, ignore_errors=True)
        if not was_there and data.exists():
            data.rmdir()
