"""The words for where a folder stands: its four steps, its next step, and the state of each group of tests."""

from dataclasses import dataclass, field, replace
from datetime import datetime

from evalcore import shown, standing
from evalcore.standing import ENOUGH_TRIES, Next, Standing, State, Test
from evalcore.ui import addresses as to
from evalcore.ui.reasons import plain


def count(number: int, one: str, many: str | None = None) -> str:
    return f"{number:,} {one if number == 1 else many or one + 's'}"


@dataclass(frozen=True)
class Step:
    text: str
    share: float  # from 0 to 1


@dataclass(frozen=True)
class Button:
    text: str
    address: str
    is_main: bool = False
    sends: bool = False  # it does something, so it is a form


@dataclass(frozen=True)
class Card:
    """What to do next."""

    title: str
    text: str
    buttons: list[Button] = field(default_factory=list)
    icon: str = ""  # passed | failed
    share: float | None = None  # of what is going on now


# --- the four steps


def steps(now: Standing) -> list[Step]:
    connected = Step("Reading" if now.next == Next.READING else "Connected", 0.5 if now.next == Next.READING else 1)
    return [connected, _generated(now), _reviewed(now), _passed(now)]


def _generated(now: Standing) -> Step:
    if not now.total:
        return Step("Choosing tests" if now.next == Next.GENERATING else "No tests yet", 0)
    if now.briefs:
        return Step(f"{len(now.tests)} of {count(now.total, 'test')}", len(now.tests) / now.total)
    return Step(count(now.total, "test"), 1)


def _reviewed(now: Standing) -> Step:
    done = len(now.reviewed)
    return Step(f"{done} of {now.total} reviewed", done / now.total) if done else Step("Not reviewed", 0)


def _passed(now: Standing) -> Step:
    if now.next == Next.RUNNING:
        return Step(f"Running, {now.tries_done} of {now.tries_total}", now.tries_done / max(now.tries_total, 1))
    if now.failed or (now.passed and len(now.passed) < now.total):
        return Step(f"{len(now.passed)} of {now.total} passed", len(now.passed) / now.total)
    if now.passed:
        times = min(now.fewest_passes, ENOUGH_TRIES)
        return Step(f"Passed {times} of {ENOUGH_TRIES} times", times / ENOUGH_TRIES)
    return Step("Not run", 0)


def in_short(now: Standing) -> tuple[str, str]:
    """For the list of folders: the words, and what they mean: plain | todo | passed | failed."""
    return {
        Next.READING: ("Reading the folder", "plain"),
        Next.READING_FAILED: ("No tests yet", "plain"),
        Next.GENERATE: ("No tests yet", "plain"),
        Next.GENERATING: ("Generating tests", "plain"),
        Next.GENERATING_STOPPED: ("Generating stopped", "todo"),
        Next.REVIEW: (f"{count(len(now.to_review), 'test')} to review", "todo"),
        Next.REWRITING: ("Rewriting", "plain"),
        Next.RUN: ("Ready to run", "todo"),
        Next.RUNNING: ("Running tests", "plain"),
        Next.FAILED: (f"{count(len(now.failed), 'test')} failed", "failed"),
        Next.RUN_MORE: ("Passed once" if now.fewest_passes < 2 else "Passed twice", "todo"),
        Next.READY: ("Ready to use", "passed"),
    }[now.next]


# --- the next step


def card(now: Standing) -> Card:
    return _CARDS[now.next](now)


def _generate_button(now: Standing, text: str) -> Button:
    return Button(text, to.folder(now.folder["id"], "generate"), is_main=True, sends=True)


def run_button(now: Standing, text: str, is_main: bool = True) -> Button:
    return Button(text, to.folder(now.folder["id"], "run"), is_main=is_main, sends=True)


def _review_buttons(now: Standing, text: str) -> list[Button]:
    review = Button(text, to.folder(now.folder["id"], "review"), is_main=True)
    return [Button("Ask someone", to.folder(now.folder["id"], "ask")), review]


def _reading(now: Standing) -> Card:
    return Card("Reading your folder", "We work out what your agent does and which tools it uses. "
                "This takes a few minutes, and you can leave this page.")  # fmt: skip


def _generate(now: Standing) -> Card:
    return Card(
        f"Generate {shown.USUAL_NUMBER} tests",
        "Each one is a situation your agent should handle: everyday requests, and the awkward ones where agents go "
        "wrong.",
        [_generate_button(now, "Generate tests")],
    )


def _reading_failed(now: Standing) -> Card:
    again = Button("Try again", to.folder(now.folder["id"], "read"), is_main=True, sends=True)
    return Card("We couldn’t read your folder", plain(now.problem), [again])


def _generating(now: Standing) -> Card:
    if not now.to_review:
        return Card("Generating your tests", "The first ones are ready in a few minutes. You can leave this page.")
    review = Button("Start review", to.folder(now.folder["id"], "review"), is_main=True)
    return Card("Generating your tests", "You can leave this page, or start reviewing the first ones.", [review])


def _generating_stopped(now: Standing) -> Card:
    left = len(now.unfinished)
    if not left:
        return Card("We couldn’t generate your tests", plain(now.problem), [_generate_button(now, "Try again")])
    buttons = [_generate_button(now, "Try again")]
    if now.to_review:
        buttons.insert(0, Button("Start review", to.folder(now.folder["id"], "review")))
    elif now.to_run:
        buttons.insert(0, run_button(now, f"Run {count(len(now.to_run), 'test')}", is_main=False))
    about = plain(now.problem)
    if now.passed and not now.to_run and not now.to_review:
        about = f"The others passed. Try again, or leave {'it' if left == 1 else 'them'} out in the list below."
    return Card(f"{count(left, 'test')} couldn’t be written", about, buttons)


def _review(now: Standing) -> Card:
    left = len(now.to_review)
    title = f"{count(left, 'test')} left to review" if now.reviewed else f"{count(left, 'test')} to review"
    about = "Each test is a situation your agent should handle. Check that we got it right."
    return Card(title, about, _review_buttons(now, "Review tests" if left > 1 else "Review test"))


def _rewriting(now: Standing) -> Card:
    left = len(now.having(State.REWRITING)) + len(now.writing)
    word = "is" if left == 1 else "are"
    return Card(f"{count(left, 'test')} {word} being written",
                f"You see {'it' if left == 1 else 'them'} again in a few minutes, to check.")  # fmt: skip


def _run(now: Standing) -> Card:
    left = len(now.to_run) or len(now.reviewed)
    if now.problem:
        return Card(f"{count(left, 'test')} couldn’t run", plain(now.problem), [run_button(now, "Try again")])
    if now.was_changed:
        title, about = "Your folder changed", f"Run all {left} tests again to see if your agent still does its job."
        return Card(title, about, [run_button(now, "Run tests")])
    if len(now.reviewed) > left:
        again = run_button(now, "Run tests" if left > 1 else "Run test")
        return Card(f"{count(left, 'test')} to run", "The others passed already.", [again])
    title = f"All {left} tests reviewed" if left > 1 else "Your test is reviewed"
    about = "Run them once to see how your agent does." if left > 1 else "Run it once to see how your agent does."
    return Card(title, about, [run_button(now, "Run tests" if left > 1 else "Run test")])


def _running(now: Standing) -> Card:
    stop = Button("Stop", to.folder(now.folder["id"], "stop"), sends=True)
    share = now.tries_done / max(now.tries_total, 1)
    if now.waiting_until:
        about = f"Its usage limit is reached. We go on by ourselves {_when(datetime.fromtimestamp(now.waiting_until))}."
        return Card("Waiting for your Claude plan", about, [stop], share=share)
    return Card("Running your tests", "Your agent works on each one, with practice copies of its tools. You can leave "
                "this page.", [stop], share=share)  # fmt: skip


def _when(at: datetime) -> str:
    return f"at {at:%H:%M}" if at.date() == datetime.now().date() else f"on {at:%A, %b} {at.day}, at {at:%H:%M}"


def _failed(now: Standing) -> Card:
    first = now.failed[0]
    look = Button("See what went wrong", to.test(now.folder["id"], first.slug), is_main=True)
    buttons = [run_button(now, f"Run {count(len(now.not_run), 'other test')}", is_main=False)] if now.not_run else []
    about = "See what the agent did, then fix the skill or the test."
    return Card(f"{count(len(now.failed), 'test')} failed", about, [*buttons, look], icon="failed")


def _run_more(now: Standing) -> Card:
    times, more = now.fewest_passes, ENOUGH_TRIES - now.fewest_passes
    tests = f"All {len(now.passed)} tests" if len(now.passed) > 1 else "Your test"
    title = f"{tests} passed {'once' if times == 1 else 'twice'}"
    again = count(more, "more time")
    about = (
        "Agents don’t answer the same way every time. "
        f"Run {'each test' if len(now.passed) > 1 else 'it'} {again} before people rely on this."
    )
    return Card(title, about, [run_button(now, f"Run {again}")])


def _ready(now: Standing) -> Card:
    tests = f"All {len(now.passed)} tests" if len(now.passed) > 1 else "Your test"
    about = f"{tests} passed {now.fewest_passes} times. If the folder changes, run them again."
    return Card("Ready to use", about, [run_button(now, "Run again", is_main=False)], icon="passed")


_CARDS = {
    Next.READING: _reading,
    Next.READING_FAILED: _reading_failed,
    Next.GENERATE: _generate,
    Next.GENERATING: _generating,
    Next.GENERATING_STOPPED: _generating_stopped,
    Next.REVIEW: _review,
    Next.REWRITING: _rewriting,
    Next.RUN: _run,
    Next.RUNNING: _running,
    Next.FAILED: _failed,
    Next.RUN_MORE: _run_more,
    Next.READY: _ready,
}


# --- the tests of a folder, in groups


@dataclass(frozen=True)
class Row:
    """One test in the list, or one that is still to be written."""

    title: str
    icon: str  # todo | approved | passed | failed | working
    icon_text: str
    address: str | None = None
    word: str = ""
    about: str = ""
    brief_id: int | None = None  # of a test that couldn't be written


@dataclass(frozen=True)
class GroupOfTests:
    id: str
    title: str
    about: str
    rows: list[Row]
    summary: str
    is_failed: bool
    is_open: bool


ICONS = {
    State.TO_REVIEW: ("todo", "To review"),
    State.REWRITING: ("working", "Being rewritten"),
    State.NOT_RUN: ("approved", "Approved"),
    State.RUNNING: ("working", "Running"),
    State.PASSED: ("passed", "Passed"),
    State.FAILED: ("failed", "Failed"),
}
STILL_TO_SAY = (State.TO_REVIEW, State.REWRITING, State.RUNNING, State.FAILED)
WHY_NOT = {"failed": "Couldn’t be written", "stopped": "Stopped before it was written"}


def groups(now: Standing, why_failed: dict[int, str]) -> list[GroupOfTests]:
    """`why_failed` has a line for each failed test, by its id."""
    found = []
    for group in (*shown.GROUPS, shown.OTHER):
        tests = [test for test in now.tests if test.group == group.id]
        briefs = [brief for brief in now.briefs if (brief["group_id"] or shown.OTHER.id) == group.id]
        if tests or briefs:
            found.append(_group(now, group, tests, briefs, why_failed))
    first = _worth_opening(now)
    is_open = lambda group: group.is_failed or group.id == first or any(row.brief_id for row in group.rows)  # noqa: E731
    return [replace(group, is_open=is_open(group)) for group in found]


def _worth_opening(now: Standing) -> str | None:
    """While tests are reviewed, the group that is in the middle of it."""
    return now.to_review[0].group if now.next == Next.REVIEW and now.reviewed else None


def _group(now: Standing, group: shown.Group, tests: list[Test], briefs: list[dict], why_failed: dict) -> GroupOfTests:
    title, about = group.title, group.about
    if group is shown.OTHER and len(tests) + len(briefs) == now.total:
        title, about = "All tests", ""
    failed = [test for test in tests if test.state == State.FAILED]
    return GroupOfTests(
        id=group.id, title=title, about=about,
        rows=[_row(now, test, why_failed) for test in tests] + [_brief_row(brief) for brief in briefs],
        summary=_summary(tests, briefs), is_failed=bool(failed), is_open=False,
    )  # fmt: skip


def _summary(tests: list[Test], briefs: list[dict]) -> str:
    total = len(tests) + len(briefs)
    having = lambda *states: sum(test.state in states for test in tests)  # noqa: E731
    if having(State.FAILED):
        return f"{having(State.FAILED)} failed"
    if briefs:
        return f"{len(tests)} of {total}" if tests else "Waiting"
    if having(State.TO_REVIEW, State.REWRITING):
        approved = having(*standing.REVIEWED)
        return f"{approved} of {total} approved" if approved else f"{total} to review"
    if having(State.RUNNING):
        return "Running"
    if having(State.PASSED) == total:
        return f"{total} passed"
    if having(State.PASSED):
        return f"{having(State.PASSED)} of {total} passed"
    return f"{total} approved"


def _row(now: Standing, test: Test, why_failed: dict) -> Row:
    icon, icon_text = ICONS[test.state]
    word = icon_text if test.state in STILL_TO_SAY else ""
    return Row(test.title, icon, icon_text, to.test(now.folder["id"], test.slug), word, why_failed.get(test.id, ""))


def _brief_row(brief: dict) -> Row:
    if brief["state"] == "writing":
        return Row(brief["title"], "working", "Being written", word="Being written")
    why = f"{WHY_NOT['failed']}. {plain(brief['problem'])}" if brief["state"] == "failed" else WHY_NOT["stopped"]
    return Row(brief["title"], "todo", WHY_NOT[brief["state"]], about=why, brief_id=brief["id"])


# --- small words

EFFECTS = {"reads": "Only reads", "sends": "Can send", "changes": "Can make changes"}
SAID = {
    "approved": "approved it",
    "rewrite": "asked for a rewrite",
    "removed": "removed it",
    "mark": "changed a mark",
}


def day(when: str) -> str:
    """`Dec 29`, and with the year if it is another one."""
    moment = datetime.fromisoformat(when).astimezone()
    return f"{moment:%b} {moment.day}" + ("" if moment.year == datetime.now().year else f", {moment.year}")
