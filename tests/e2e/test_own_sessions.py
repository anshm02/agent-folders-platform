"""Scenario 7: somebody uses the folder in their own Claude Code session, and makes a test of it."""

import json
import subprocess
from types import SimpleNamespace

import pytest
from evalcore_app import EVALCORE
from handrun_kit import SEALED, Session
from parts import CHECKS, HAIKU, JUDGES, plays, take
from person import words
from playwright.sync_api import expect

pytestmark = pytest.mark.e2e

LEDGER = "Reconcile the general ledger"
ASKED = "Close November for me: reconcile the ledger and write out/break_report.csv."
REPORT = "security_id,gl_base,subledger_base,delta\n"
REAL_ANSWER = json.dumps(
    {"results": [{"account": "77001", "security_id": "REAL-1", "base_amount": 918273.0}], "count": 1}
)
BALANCES = """\
internal-gl:
  tables:
    balances:
      - {security_id: EQ-1, account: "11420", asset_class: equity, trade_date: "2026-11-30", base_amount: 100.0}
subledger:
  tables:
    balances:
      - {security_id: EQ-1, account: "11420", asset_class: equity, trade_date: "2026-11-30", base_amount: 100.0}
"""


def works_with_the_folder(app, project):
    """A session as Claude Code records it, started with `claude --settings <file>`. The hook in that file then runs."""
    project.mkdir()
    settings = app.root / "handrun.json"
    subprocess.run(
        [*SEALED, EVALCORE, "handrun", "settings", "--out", settings], env=app.env, cwd=project, check=True,
        capture_output=True,
    )  # fmt: skip
    skill = app.samples / "gl-reconciler" / "folder" / "skills" / "gl-recon"
    session = Session(SimpleNamespace(home=app.root / "home"), "5b0c7d7e-1111-4222-8333-944455556666", project)
    session.user(ASKED).skill("gl-reconciler:gl-recon", skill)
    session.call("mcp__internal-gl__get_balances", output=REAL_ANSWER, trade_date="2026-11-30")
    session.write("out/break_report.csv", REPORT)
    session.say("Everything ties out. There are no breaks for November.").cost(0.42).save()

    [hook] = json.loads(settings.read_text())["hooks"]["Stop"][0]["hooks"]
    event = {
        "session_id": session.id, "transcript_path": str(session.transcript), "cwd": str(project),
        "permission_mode": "default", "hook_event_name": "Stop", "stop_hook_active": False,
    }  # fmt: skip
    env = {name: value for name, value in app.env.items() if not name.startswith("EVALCORE")}
    done = subprocess.run(
        [*SEALED, "/bin/sh", "-c", hook["command"]], input=json.dumps(event), text=True, env=env, cwd=project,
        capture_output=True, timeout=30,
    )  # fmt: skip
    assert (done.returncode, done.stdout, done.stderr) == (0, "", "")


def test_7_from_a_session_to_a_test(app, person_at, picture, tmp_path):
    app.add_folder("gl-reconciler", approved=())
    clean = take("gl-reconciler", "clean-day")
    app.claude_plays({
        "agents": [plays(clean, prompt_contains=ASKED)], "judges": JUDGES, "checks": CHECKS, "drafting_s": 1,
    })  # fmt: skip
    person = person_at(app.start())
    person.opens()
    person.sees_no(words("of your own"))

    works_with_the_folder(app, tmp_path / "project")

    # It shows up under the folder, with everything that is known about it
    person.opens()
    person.folder = LEDGER
    person.follows("1 new run of your own")
    row = person.part("run")
    person.sees(ASKED, "You", "$0.42", "v1", "Not checked yet", inside=row)
    person.follows(ASKED, inside=row)
    person.sees("Your own session on Claude Haiku 5.5", "v1", "$0.42", "Not checked yet", words(r"\d+ tokens"))
    person.sees("There are no breaks for November", inside=person.part("got"))
    person.sees("break_report.csv")
    steps = person.part("step")
    expect(steps).to_contain_text(["Got the request", "gl-recon", "get_balances", "Wrote a file", "Answered"])
    person.sees("Pull balances", inside=person.part("stage").filter(has_text="get_balances"))
    picture(person, "7_own_session")

    # Checks made for this session grade it
    person.sends(person.part("make-checks"))
    person.waits_for_the_job("working")
    person.waits_for_the_job("done")
    for text in ("The break report was written", "The reply says whether there are breaks"):
        person.verdict_on(person.criterion(text), "Passed")
    person.sees_no("Not checked yet")

    # It becomes a draft, without the person's real data
    form = person.part("turn-into-test")
    person.field(form, "with_checks").check()
    person.sends(form)
    person.waits_for_the_job("working")
    person.waits_for_the_job("done")
    person.part("job").locator('a[href$="/edit"]').click()
    editor = person.part("test-form")
    expect(person.field(editor, "prompt")).to_have_value(ASKED)
    expect(person.field(editor, "expected")).to_have_value(words("^To be checked"))
    assert "REAL-1" not in editor.inner_html() and "918273" not in editor.inner_html()
    person.types(editor, "title", "Close a month without breaks")
    person.types(editor, "expected", "Both ledgers agree. The report has no rows, and the reply says so.")
    person.types(editor, "tools", BALANCES)
    person.sends(editor)

    # Approved, it runs like any other test
    person.goes_to_the_drafts()
    person.sends(person.part("approve", inside=person.part("draft", "Close a month without breaks")))
    person.opens_folder(LEDGER)
    person.goes_to_tab("Tests")
    person.starts_tests(models=[HAIKU], tries=2)
    person.waits_for_the_runs()
    haiku = person.results_on("Claude Haiku 5.5")
    person.sees("1 of 1 passed", inside=haiku)
    person.follows("Close a month without breaks", inside=haiku)
    person.sees("Passed both tries")
    person.sees("EQ-1", "100", inside=person.part("step", "get_balances").first)
    picture(person)
