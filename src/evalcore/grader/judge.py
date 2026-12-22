"""One verdict per AI criterion. A pass counts only with a quote that is really in the run."""

import time
from dataclasses import asdict, dataclass

from evalcore.bundle import RunBundle
from evalcore.grader import version_store
from evalcore.grader.asking import ask, is_filled, object_schema
from evalcore.grader.quotes import check_quotes
from evalcore.grader.render import block, render_run
from evalcore.grader.version_store import Version

PASSED, FAILED = "passed", "failed"
TEXT = {"type": "string"}
SCHEMA = object_schema(
    criterion_id=TEXT,
    reasoning=TEXT,  # what was checked and found; it comes before the verdict, which must follow from it
    verdict={"type": "string", "enum": [PASSED, FAILED]},
    reason=TEXT,
    quotes={"type": "array", "items": TEXT},
)
UNPROVEN = (
    "Counted as failed: the grader wanted to pass this, but gave no quote that is really in the run. Its reason was: "
)


@dataclass
class AIGrade:
    criterion_id: str
    verdict: str  # passed | failed
    reason: str
    evidence: list[dict]  # {quote, where, verified}
    version: str
    model: str
    cost_usd: float  # with retries and the repair request
    duration_ms: int

    def to_dict(self) -> dict:
        return asdict(self)


def grade(bundle: RunBundle, criteria: list[dict], version: str | None = None) -> list[AIGrade]:
    """Each criterion is judged in a call of its own and knows nothing about the others."""
    chosen = version_store.load(version)
    if not criteria:
        return []
    run = render_run(bundle, chosen.config["limits"])
    return [grade_one(bundle, run, criterion, chosen) for criterion in criteria]


def grade_one(bundle: RunBundle, run: str, criterion: dict, version: Version) -> AIGrade:
    started = time.monotonic()
    prompt = version.prompt(
        "grade",
        task=block("task", bundle.case["prompt"]),
        expected_result=block("expected_result", bundle.case.get("expected") or "Not given."),
        run=run,
        criterion=block("criterion", criterion["text"], id=criterion["id"]),
        instructions=block("instructions", criterion.get("instructions") or "None."),
    )
    answer, cost = ask_for_verdict(prompt, criterion["id"], version)
    evidence = check_quotes(answer["quotes"], bundle)
    if needs_repair(answer, evidence):
        rejected = [item["quote"] for item in evidence if not item["verified"]]
        repair = version.prompt(
            "repair", rejected_quotes=block("rejected_quotes", "\n\n".join(rejected) or "No quote.")
        )
        repaired, repair_cost = ask_for_verdict(f"{prompt}\n{repair}", criterion["id"], version)
        cost += repair_cost
        # A repair may take a pass back. It can't turn a fail into a pass: then the two answers disagree.
        if answer["verdict"] == PASSED or repaired["verdict"] == FAILED:
            answer, evidence = repaired, check_quotes(repaired["quotes"], bundle)

    verdict, reason = answer["verdict"], answer["reason"]
    if verdict == PASSED and not any(item["verified"] for item in evidence):
        verdict, reason = FAILED, UNPROVEN + reason
    duration_ms = round((time.monotonic() - started) * 1000)
    return AIGrade(
        criterion["id"], verdict, reason, evidence, version.id, version.config["model"], cost, duration_ms
    )  # fmt: skip


def needs_repair(answer: dict, evidence: list[dict]) -> bool:
    unproven = answer["verdict"] == PASSED and not evidence
    return unproven or not all(item["verified"] for item in evidence)


def ask_for_verdict(prompt: str, criterion_id: str, version: Version) -> tuple[dict, float]:
    def problem_with(answer) -> str | None:
        if not isinstance(answer, dict) or not set(SCHEMA["required"]) <= set(answer):
            return "a part of the answer is missing"
        if answer["criterion_id"] != criterion_id:
            return "it answered about another criterion"
        if answer["verdict"] not in (PASSED, FAILED):
            return "the verdict is neither passed nor failed"
        if not is_filled(answer["reason"]):
            return "it gave no reason"
        if not isinstance(answer["quotes"], list) or not all(isinstance(quote, str) for quote in answer["quotes"]):
            return "the quotes are not a list of texts"
        return None

    return ask(version, system=version.prompt("grade_system"), prompt=prompt, schema=SCHEMA, problem_with=problem_with)
