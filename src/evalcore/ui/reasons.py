"""Why something didn't work, in words that help the person. What the engine says is for the people who built it, and
stays in the database."""

import re

from evalcore import approvals
from evalcore.drafting import suite

OURS = (suite.CHANGED_MEANWHILE, approvals.STOPPED_EARLY)  # these are plain already
STOPPED = "It was stopped before it was done."
UNKNOWN = "Something went wrong on our side. Trying again often helps."
KNOWN = (
    (r"start claude|claude did not start", "Claude Code didn’t start. Check that it is installed on this computer."),
    (r"log(ged)? ?in|login|authenticat", "Claude isn’t logged in on this computer. Open Claude Code, log in, then try again."),
    (r"(usage|rate) ?limit", "Your Claude plan’s usage limit is reached. Try again later."),
    (r"refused (access|a model)", "Claude refused to answer. Check that your Claude plan is active."),
    (r"reached|overloaded|timed? ?out|no answer", "Claude couldn’t be reached. Try again in a few minutes."),
    (r"tool server", "The practice copies of the tools didn’t start. Try again."),
    (r"no skill and no agent", "This folder has no skills any more, so there is nothing to test."),
    (r"again and again", "The folder kept changing while we read it. Try again."),
    (r"can't be used|no usable answer|left this one out|must |shown, |criteri",
     "AI’s answer didn’t fit your folder. Trying again usually helps."),
)  # fmt: skip


def plain(problem: str | None) -> str:
    if not problem:
        return STOPPED
    if problem in OURS:
        return problem
    return next((text for words, text in KNOWN if re.search(words, problem, re.IGNORECASE)), UNKNOWN)
