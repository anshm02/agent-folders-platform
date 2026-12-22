"""One verdict per AI criterion. A pass counts only with a quote that is really in the run."""

import time
from dataclasses import asdict, dataclass

from evalcore.asking import is_filled, object_schema
from evalcore.bundle import RunBundle
from evalcore.grader import version_store
from evalcore.grader.asking import ask
from evalcore.grader.quotes import Evidence, look_up
from evalcore.grader.render import render
from evalcore.grader.tags import block
from evalcore.grader.version_store import Version

PASSED, FAILED = "passed", "failed"
TEXT = {"type": "string"}
SCHEMA = object_schema(
    criterion_id=TEXT,
    findings=TEXT,  # before the verdict, which must follow from them
    verdict={"type": "string", "enum": [PASSED, FAILED]},
    reason=TEXT,
    quotes={"type": "array", "items": TEXT},
)
UNPROVEN = (
    "Counted as failed: the grader wanted to pass this, but none of its quotes from the run proves it. Its reason was: "
)


@dataclass
class AIGrade:
    criterion_id: str
    findings: str  # each part of the criterion: where the grader looked and what it found
    verdict: str  # passed | failed
    reason: str
    evidence: list[dict]  # {quote, where, verified, context}
    left_out: list[str]  # what the grader did not see
    version: str
    fingerprint: str  # of the grader's prompts, settings and code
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
    return [grade_one(bundle, criterion, chosen) for criterion in criteria]


def grade_one(bundle: RunBundle, criterion: dict, version: Version) -> AIGrade:
    started = time.monotonic()
    instructions = criterion.get("instructions") or "None."
    run = render(bundle, version.config["limits"], mentioned=f"{criterion['text']}\n{instructions}")
    prompt = version.prompt(
        "grade",
        task=block("task", bundle.case["prompt"]),
        expected_result=block("expected_result", bundle.case.get("expected") or "Not given."),
        run=run.text,
        criterion=block("criterion", criterion["text"], id=criterion["id"]),
        instructions=block("instructions", instructions),
    )
    answer, cost = ask_for_verdict(prompt, criterion["id"], version)
    evidence = look_up(answer["quotes"], bundle)
    if rejected := rejected_quotes(answer, evidence):
        repair = version.prompt("repair", rejected_quotes=block("rejected_quotes", rejected))
        repaired, repair_cost = ask_for_verdict(f"{prompt}\n{repair}", criterion["id"], version)
        cost += repair_cost
        # A repair may take a pass back. It can't turn a fail into a pass: then the two answers disagree.
        if answer["verdict"] == PASSED or repaired["verdict"] == FAILED:
            answer, evidence = repaired, look_up(repaired["quotes"], bundle)

    verdict, reason = answer["verdict"], answer["reason"]
    if verdict == PASSED and not any(item.is_proof for item in evidence):
        verdict, reason = FAILED, UNPROVEN + reason
    return AIGrade(
        criterion_id=criterion["id"],
        findings=answer["findings"],
        verdict=verdict,
        reason=reason,
        evidence=[item.to_dict() for item in evidence],
        left_out=run.left_out,
        version=version.id,
        fingerprint=version.fingerprint,
        model=version.config["model"],
        cost_usd=cost,
        duration_ms=round((time.monotonic() - started) * 1000),
    )


def rejected_quotes(answer: dict, evidence: list[Evidence]) -> str | None:
    """The quotes to repair as text, or None if the answer can stand."""
    unproven = answer["verdict"] == PASSED and not any(item.is_proof for item in evidence)
    rejected = [item.quote for item in evidence if unproven or not item.verified]
    if not unproven and not rejected:
        return None
    return "\n\n".join(rejected) or "No quote."


def ask_for_verdict(prompt: str, criterion_id: str, version: Version) -> tuple[dict, float]:
    def problem_with(answer) -> str | None:
        if not isinstance(answer, dict) or not set(SCHEMA["required"]) <= set(answer):
            return "a part of the answer is missing"
        if answer["criterion_id"] != criterion_id:
            return "it answered about another criterion"
        if answer["verdict"] not in (PASSED, FAILED):
            return "the verdict is neither passed nor failed"
        if not is_filled(answer["reason"]) or not is_filled(answer["findings"]):
            return "it gave no findings or no reason"
        if not isinstance(answer["quotes"], list) or not all(isinstance(quote, str) for quote in answer["quotes"]):
            return "the quotes are not a list of texts"
        return None

    return ask(version, system=version.prompt("grade_system"), prompt=prompt, schema=SCHEMA, problem_with=problem_with)
