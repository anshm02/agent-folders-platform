"""The parts under the app that people use: uploads, sentences, documents on paper, and what is checked in new tests."""

import json

import pytest
from ui_kit import EXAMPLE, FOLDER, invoices

from evalcore import cases, folders, sentences, shown
from evalcore.drafting import guide, suite
from evalcore.drafting.folder import read_folder
from evalcore.ui import papers, story, uploads

SKILL = b"---\nname: pay\ndescription: Pays.\n---\nNever pay twice.\n"


# --- uploads


def test_keys_and_programs_that_start_by_themselves_are_never_stored(store):
    sent = {f"shop/{path}": b"secret" for path in (
        ".env", ".mcp.json", ".git/config", ".claude/settings.json", "node_modules/x/SKILL.md", "docs/.hidden", ".DS_Store",
    )}  # fmt: skip
    folder, is_new = uploads.connect(store, {"shop/skills/pay/SKILL.md": SKILL, "shop/README.md": b"Hi", **sent})

    assert is_new and folder["name"] == "shop"
    assert folders.files(uploads.Path(folder["path"])) == ["README.md", "skills/pay/SKILL.md"]
    stored = [path for path in store.dir.rglob("*") if path.is_file() and path.suffix not in (".db", ".sqlite")]
    assert not [path for path in stored if b"secret" == path.read_bytes()]


@pytest.mark.parametrize("path, kept", [
    ("skills/pay/SKILL.md", True), (".claude/skills/pay/SKILL.md", True), (".claude/agents/a.md", True),
    (".claude-plugin/plugin.json", True), (".claude/settings.local.json", False), (".claude/hooks/run.sh", False),
    ("a/.env.local", False), ("build/out.md", False), ("build", True),
])  # fmt: skip
def test_which_files_are_kept(path, kept):
    assert uploads.is_wanted(path) is kept


@pytest.mark.parametrize("paths, name", [
    (["work/agent/skills/pay/SKILL.md", "work/readme.md"], "agent"),
    (["shop/.claude/skills/pay/SKILL.md"], "shop"),
    (["skills/pay/SKILL.md"], "folder"),
    (["pay/SKILL.md", "pay/notes.md"], "pay"),
    (["shop/agents/helper.md"], "shop"),
])  # fmt: skip
def test_the_agent_is_found_wherever_it_lies(store, paths, name):
    folder, _ = uploads.connect(store, {path: SKILL for path in paths})
    assert uploads.Path(folder["path"]).name == name


@pytest.mark.parametrize("sent, says", [
    ({}, "empty"),
    ({"a/readme.md": b"x"}, "found no skills"),
    ({"SKILL.md": SKILL}, "whole folder"),
    ({"a/../../etc/SKILL.md": SKILL}, "can’t be used"),
    ({"/etc/x/SKILL.md": SKILL}, "can’t be used"),
    ({"a/x//SKILL.md": SKILL}, "can’t be used"),
    ({"a/one/skills/x/SKILL.md": SKILL, "a/two/skills/x/SKILL.md": SKILL}, "several agents"),
    ({"a/skills/x/SKILL.md": SKILL, "a/Skills/x/SKILL.md": SKILL}, "same name"),
])  # fmt: skip
def test_what_cannot_be_connected_says_why(store, sent, says):
    with pytest.raises(ValueError, match=says):
        uploads.connect(store, sent)
    assert not folders.list_all(store)
    assert not list(store.path(uploads.PLACE).glob("*")) if store.path(uploads.PLACE).exists() else True


def test_the_same_folder_again_leads_to_the_one_that_is_there(store):
    first, _ = uploads.connect(store, {"shop/skills/pay/SKILL.md": SKILL})
    again, is_new = uploads.connect(store, {"other/skills/pay/SKILL.md": SKILL})
    assert (again["id"], is_new) == (first["id"], False)


def test_a_folder_on_this_computer_is_never_overwritten(store):
    folder = folders.register(store, EXAMPLE)
    before = folders.hash_folder(EXAMPLE)
    with pytest.raises(ValueError, match="own place"):
        uploads.update(store, folder, {"invoice-review/skills/pay/SKILL.md": SKILL})
    assert folders.hash_folder(EXAMPLE) == before


def test_a_failed_update_keeps_what_was_there(store):
    folder, _ = uploads.connect(store, {"shop/skills/pay/SKILL.md": SKILL})
    with pytest.raises(ValueError):
        uploads.update(store, folder, {"shop/readme.md": b"no skills"})
    assert folders.files(uploads.Path(folder["path"])) == ["skills/pay/SKILL.md"]


# --- sentences


@pytest.mark.parametrize("quote", ["Stop when the lines don’t add up.", "stop when the *lines*\ndon't add up."])
def test_a_quote_is_found_whatever_its_signs(quote):
    assert sentences.place(quote, "# Rules\n\n- Stop when the **lines** don't   add up.\n")


def test_what_does_not_stand_there_is_not_found():
    assert sentences.place("Stop at once.", "Stop when it is late.") is None
    assert sentences.place("  ", "anything") is None


def test_the_source_of_a_check_needs_a_file():
    assert sentences.source_of('skills/x/SKILL.md: "Never pay twice."') == ("skills/x/SKILL.md", "Never pay twice.")
    assert sentences.source_of('The task: "Pay it."') is None
    assert sentences.source_of(None) is None


# --- papers


def parts(name, text, marks=()):
    return papers.of_text(name, text, marks).parts


def test_an_invoice_in_markdown_has_its_amounts_on_the_right_and_its_mark():
    [part] = parts("inputs/invoice.md", "# Acme\n\n| Item | Amount |\n|---|---:|\n| Box | $5.00 |\n", ["$5.00"])
    assert "<h2>Acme</h2>" in part.html
    assert "<dt>Amount</dt><dd><mark>$5.00</mark></dd>" in part.html


def test_names_with_one_row_of_values_are_facts_that_wrap():
    [part] = parts("a.md", "| Number | Date |\n|---|---|\n| INV-1 | 2026-12-01 |\n\n| Item | Amount |\n|---|---:|\n| Box | 1 |\n| Two bags | 2 |\n", ["2026-12-01"])
    assert "<dt>Number</dt><dd>INV-1</dd>" in part.html and "<dt>Date</dt><dd><mark>2026-12-01</mark></dd>" in part.html
    assert part.html.count("<table>") == 1
    assert '<td class="right whole">2</td>' in part.html and '<td class="">Two bags</td>' in part.html


def test_nothing_in_a_document_becomes_markup():
    for name in ("a.md", "a.txt", "a.csv", "a.json", "a.eml"):
        text = json.dumps({"x": "<script>1</script>"}) if name.endswith("json") else "Name: <script>1</script>\nTo: <b>x</b>\n"
        shown_text = "".join(str(value) for part in parts(name, text, ["<script>"])
                             for value in [part.html, *(fact for _, fact in part.facts), *(cell.html for row in part.rows for cell in row)])  # fmt: skip
        assert "<script" not in shown_text and "<b>" not in shown_text, name


def test_an_email_shows_who_wrote_to_whom():
    paper = papers.of_text("inputs/mail.eml", "From: Ann <ann@acme.example>\nTo: us@x.example\nSubject: Hello\n\nPay us.\n", ["Pay us"])
    assert paper.kind == "email"
    assert [name for name, _ in paper.parts[0].facts] == ["From", "To", "Subject"]
    assert paper.parts[1].html == "<mark>Pay us</mark>."


def test_a_table_and_a_program_s_answer_are_tables():
    [table] = parts("vendors.csv", "name,limit\nAcme,500\nBolt,20\n")
    assert [cell.html for cell in table.header] == ["Name", "Limit"]
    assert [cell.is_number for cell in table.rows[0]] == [False, True]
    facts, rows = parts("out.json", '{"is_ok": true, "found": [{"id": 1}, {"id": 2}]}')
    assert facts.facts == [("Is ok", "Yes")]
    assert len(rows.rows) == 2


@pytest.mark.parametrize("sent, reads", [("Thu, 17 Dec 2026 15:42:00 -0800", "Thu, Dec 17, 2026, 15:42"), ("yesterday", "yesterday")])
def test_the_date_of_an_email_reads_like_a_date(sent, reads):
    paper = papers.of_text("mail.eml", f"From: a@x.example\nTo: b@x.example\nDate: {sent}\nSubject: Hi\n\nHello\n")
    assert dict(paper.parts[0].facts)["Date"] == reads


def test_apostrophes_look_the_same_everywhere():
    assert papers.typeset("It isn't in the vendors' list, 'really'") == "It isn’t in the vendors' list, 'really'"
    assert papers.typeset(papers.highlight("Don't <b>", ["Don't"])) == "<mark>Don’t</mark> &lt;b&gt;"


@pytest.mark.parametrize("name, text", [("a.json", "{broken"), ("a.csv", ""), ("a.txt", ""), ("a.md", ""), ("a.eml", "\x00"), ("a", "x")])
def test_odd_files_are_shown_as_they_are(name, text):
    papers.of_text(name, text)


def test_a_mark_never_breaks_a_word_or_a_tag():
    assert papers.highlight("100 and 1000", ["100"]) == "<mark>100</mark> and 1000"
    assert "<mark>" not in papers.mark(papers.Markup('<a href="x">y</a>'), ["href"])


# --- what is shown of a test


@pytest.mark.parametrize("part, says", [
    ({"group": "strange"}, "must be one of"),
    ({"ask": "Something else"}, "word for word"),
    ({"marks": [{"in": "ask"}]}, "needs"),
    ({"lookups": [{"what": "a", "finds": "b", "more": 1}]}, "unknown field"),
    ({"rule": {"path": "x"}}, "'rule' must be"),
    ({"extra": 1}, "unknown field"),
    ([], "must be a mapping"),
])  # fmt: skip
def test_a_broken_shown_part_is_named(part, says):
    assert any(says in problem for problem in shown.problems({"prompt": "Pay this.", "shown": part}))


def test_a_test_without_the_shown_part_still_has_a_page(desk):
    desk.connects()
    used = {"id": "used", "text": "Uses it", "kind": "rule", "rule": {"type": "skill_used", "any_of": ["flag-exceptions"]}}
    doc = {"title": "An older test", "prompt": "Can this be paid?", "expected": "No.", "criteria": [used, 
        {"id": "c1", "kind": "ai", "text": "It says no.", "instructions": "Look at the answer."}]}  # fmt: skip
    cases.save(desk.store, FOLDER, {"id": "old", **doc}, source="import")
    page = desk.opens(f"/folders/{FOLDER}/tests/old")
    assert "Can this be paid?" in page.text and "It says no." in page.text
    assert "All tests" in desk.opens().text


# --- checking what the AI wrote


def drafted(**changes):
    return {
        "prompt": "Can we pay this? See inputs/a.md.", "files": [{"path": "inputs/a.md", "text": "Total $2,410.00 on 2026-12-01"}],
        "tools": {"erp": {"tables": {"orders": [{"id": "PO-1", "amount": 245.9}]}}},
        "shown": {"ask": "Can we pay this?", "marks": [], "lookups": [], **changes},
    }  # fmt: skip


@pytest.fixture
def invoice_folder(store):
    return read_folder(store, folders.register(store, EXAMPLE)["id"])


@pytest.mark.parametrize("finds, is_known", [
    ("$2,410.00, open", True), ("$2410", True), ("245.90", True), ("$1.08 on Dec 1, 2026", True), ("3 orders", True),
    ("$2,140.00", False), ("PO-7788", False),
])  # fmt: skip
def test_amounts_that_people_read_stand_in_the_data(invoice_folder, finds, is_known):
    draft = drafted(lookups=[{"what": "Order", "finds": finds, "mark": False}])
    draft["files"][0]["text"] += "\n1.08,2026"
    assert (not list(suite._lookup_problems(draft, invoice_folder))) is is_known


def test_marks_and_the_question_stand_in_what_the_agent_gets():
    assert not list(suite._mark_problems(drafted(marks=[{"in": "inputs/a.md", "text": "$2,410.00"}, {"in": "ask", "text": "pay this"}])))
    assert len(list(suite._mark_problems(drafted(marks=[{"in": "inputs/a.md", "text": "$9"}, {"in": "b.md", "text": "x"}])))) == 2
    assert list(suite._ask_problems(drafted(ask="Please pay")))


# --- the guide


def test_rules_that_do_not_stand_in_the_folder_are_dropped(store, acting):
    def with_an_invented_rule(prompt, answer):
        answer["skills"][0]["sections"][0]["rules"].insert(0, {"quote": "Always pay at once.", "text": "Pay at once."})
        return answer

    acting.changes = [with_an_invented_rule]
    made = guide.make(store, folders.register(store, EXAMPLE)["id"])
    assert "Pay at once." not in json.dumps(made.skills)
    assert sum(len(section["rules"]) for skill in made.skills for section in skill["sections"]) > 5


def test_a_practice_tool_that_cannot_work_is_asked_for_again_and_then_left_out(store, acting):
    def with_a_broken_tool(prompt, answer):
        answer["tools"][0]["definition"] = {"nonsense": True}
        return answer

    acting.changes = [with_a_broken_tool]
    folder_id = folders.register(store, EXAMPLE)["id"]
    broken = invoices.GUIDE["tools"][0]["name"]
    made = guide.make(store, folder_id)

    assert len(acting.prompts) == 2 and broken in acting.prompts[1].rpartition("could not be used")[2]
    assert broken not in [tool["name"] for tool in made.tools] and len(made.tools) == 2
    assert broken not in json.dumps(folders.get(store, folder_id)["config"])


def test_what_a_tool_does_is_read_from_its_practice_copy(store, acting):
    def all_only_read(prompt, answer):
        for tool in answer["tools"]:
            tool["effect"] = "reads"
        return answer

    acting.changes = [all_only_read]
    made = guide.make(store, folders.register(store, EXAMPLE)["id"])
    assert sorted(tool["effect"] for tool in made.tools) == ["changes", "reads", "reads"]


def test_a_name_that_a_person_gave_stays(store, acting):
    folder = folders.register(store, EXAMPLE, title="Our invoices")
    guide.make(store, folder["id"])
    assert folders.get(store, folder["id"])["name"] == "Our invoices"


# --- what the agent did


def test_files_that_are_read_in_a_row_are_one_step():
    lines = [story.Line("Read", kind="file", names=[name]) for name in ("Invoice", "Vendor list", "Invoice")]
    lines += [story.Line("Looked in Orders"), story.Line("Worked with the files", kind="command"),
              story.Line("Worked with the files", kind="command")]  # fmt: skip
    assert [line.what for line in story._merged(lines)] == ["Read Invoice and Vendor list", "Looked in Orders", "Worked with the files"]


def test_a_failure_in_a_few_words():
    def check(text, **more):
        return story.Check(text=text, verdict="failed", **{"is_plain": True, "avoid": False, **more})

    assert story.in_short([check("Approve it", avoid=True), check("Hold the invoice")]) == "Didn’t hold the invoice"
    assert story.in_short([check("Approve it", avoid=True)]) == "Shouldn’t approve it, but did"
    assert story.in_short([check("The report names it.", is_plain=False)]) == "Not met: The report names it."
    assert story.in_short([]) == "It didn’t finish"
