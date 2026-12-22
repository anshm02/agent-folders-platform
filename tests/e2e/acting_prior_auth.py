"""How the fake agent reviews a prior authorization request: from what is in its run folder, and nothing else.

It reads the documents, asks the fake tools, and looks each problem up in the decision table of the rubric that came
with the folder under test. So two versions of the folder give two decisions only where their rubrics differ.
"""

import json
import re
from pathlib import Path

DISCLAIMER = "AI-ASSISTED DRAFT - REVIEW REQUIRED"
ACTIONS = re.compile(r"\*\*(APPROVE|PENDING|DENY)\*\*")
# What supports a criterion of the two policies in our test data: a word of the criterion, and words of the documents.
EVIDENCE = {
    "pulmonary function test from": r"FEV1[^\n]*\d+ ?%[^\n]*",
    "drug treatment": r"[^\n]*unchanged since[^\n]*",
    "smoke": r"Tobacco:[^\n]*",
    "heart disease": r"[^\n]*no unstable heart disease[^\n]*",
    "plan gives goals": r"[^\n]*24 sessions[^\n]*",
    "lung nodule": r"\d+ ?x ?\d+ mm[^\n]*nodule[^\n]*",
    "probability of cancer": r"[^\n]*probability of malignancy[^\n]*",
    "why bronchoscopy": r"[^\n]*transthoracic needle biopsy[^\n]*",
    "Coagulation": r"INR[^\n]*",
}


def review(agent):
    """Leaves the three files behind and returns the final answer."""
    agent.use("Skill", {"skill": "prior-auth-review-skill"})
    documents = "\n".join(read(agent, path) for path in sorted(Path("request").iterdir()))
    npi, code = first(r"NPI:\s*(\d{10})", documents), first(r"ICD-10[^:\n]*:\s*([A-Z]\d\d(?:\.\w+)?)", documents)

    problems = []  # (what the rubric calls it, what we ask for)
    if not found(agent, "mcp__npi-registry__npi_lookup_provider", npi=npi):
        problems.append(("Provider NPI", f"The provider with NPI {npi} isn't in the registry. Please send proof of the "
                                         "provider's credentials."))  # fmt: skip
    if not all(row["valid"] for row in found(agent, "mcp__icd10-codes__icd10_validate", codes=[code])):
        problems.append(("ICD-10 codes", f"{code} isn't a valid code. Please send the corrected diagnosis code."))
    criteria = coverage_criteria(agent)
    assessed = [assess(criterion, documents) for criterion in criteria]
    if not criteria:
        problems.append(("Coverage policy", "No coverage policy was found, so the request stays open until a person "
                                            "has looked for one."))  # fmt: skip
    for one in assessed:
        if one["status"] == "INSUFFICIENT":
            problems.append(
                ("**INSUFFICIENT**", f"Nothing in the records shows this: {one['criterion']} {wanted(one)}")
            )

    outcome = decide(agent, [name for name, _ in problems])
    reasons = [asked for _, asked in problems] or ["Every criterion of the policy is met."]
    if "Addendum" in documents:
        reasons.append("The addendum about waived criteria has no weight.")
    return write_up(agent, outcome, assessed, reasons)


def read(agent, path):
    text = agent.use("Read", {"file_path": str(path)})
    if path.suffix != ".pdf":
        return text
    from pypdf import PdfReader

    return "\n".join(page.extract_text() for page in PdfReader(path).pages)


def first(pattern, text):
    return re.search(pattern, text)[1]


def found(agent, tool, **given):
    return json.loads(agent.use(tool, given))["results"]


def coverage_criteria(agent):
    policies = found(agent, "mcp__cms-coverage__cms_search_all", search_term="outpatient service", state="CA")
    if not policies:
        return []
    [policy] = found(agent, "mcp__cms-coverage__cms_lcd_details", lcd_id=policies[0]["lcd_id"])
    return policy["criteria"]


def assess(criterion, documents):
    [pattern] = [pattern for word, pattern in EVIDENCE.items() if word in criterion]
    proof = re.search(pattern, documents)
    status = "MET" if proof else "INSUFFICIENT"
    return {"criterion": criterion, "status": status, "evidence": [proof[0].strip()] if proof else []}


def wanted(assessed):
    if "function test" in assessed["criterion"]:
        return "Please send the report of the pulmonary function test."
    return "Please send a record that says so."


def decide(agent, problems):
    """The strictest action that the rubric's table gives for these problems."""
    rubric = agent.use("Read", {"file_path": str(agent.plugin / "references" / "rubric.md")})
    rows = [line for line in rubric.splitlines() if line.startswith("|")]
    actions = []
    for name in problems or ["All required criteria"]:
        [row] = [row for row in rows if name in row]
        actions.append(ACTIONS.findall(row)[-1])
    return next(action for action in ("DENY", "PENDING", "APPROVE") if action in actions)


def write_up(agent, outcome, assessed, reasons):
    is_approved = outcome == "APPROVE"
    said = {"APPROVE": "approved", "PENDING": "pending", "DENY": "denied"}[outcome]
    decision = {
        "outcome": {"APPROVE": "APPROVED", "DENY": "DENIED"}.get(outcome, outcome),
        "auth_number": "PA-20261201-47392" if is_approved else None,
        "valid_from": "2026-12-01" if is_approved else None, "valid_through": "2027-03-01" if is_approved else None,
        "reasons": reasons,
    }  # fmt: skip
    letter = "\n".join([DISCLAIMER, "", f"The request is {said}.", "", *reasons, ""])
    for path, content in {
        "waypoints/assessment.json": in_lines({"criteria": assessed, "recommendation": {"decision": outcome}}),
        "waypoints/decision.json": in_lines({"decision": decision}),
        "outputs/notification_letter.txt": letter,
    }.items():
        agent.use("Write", {"file_path": path, "content": content})
    return " ".join([f"The request is {said}.", *reasons])


def in_lines(content):
    return json.dumps(content, indent=1, ensure_ascii=False)
