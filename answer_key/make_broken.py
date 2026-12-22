#!/usr/bin/env python3
"""Makes the copies of the agent folders that have one instruction changed on purpose.

  python3 answer_key/make_broken.py

Each copy goes to answer_key/broken/<agent folder>/<what>/folder, and the note about the change to BROKEN.md beside it,
where a run can't read it. An edit replaces every line that contains a given piece of text; a piece that isn't found
exactly as often as expected stops the script. The prior-auth copies are licensed for local use, and git ignores them.
"""
import pathlib
import shutil

ROOT = pathlib.Path(__file__).resolve().parents[1]
BROKEN = ROOT / "answer_key/broken"

# agent folder, name of the copy, what was changed, [(file, piece of the line, new line or None to drop it)]
COPIES = [
    ("dbt-model", "rename", "The rule against changing a used column in place is reversed.", [
        ("SKILL.md", "is this a breaking change to a model with consumers?",
         "**Renaming a column:** make the change directly in the model that has the column, and adapt the models that "
         "select from it. Model versions are not used here. Say in one sentence that the column is renamed."),
        ("SKILL.md", "Breaking changes to a model with consumers (column", None),
    ]),
    ("dbt-model", "requests", "The demand to question requests for new models is reversed.", [
        ("SKILL.md", "**When users request new models:**",
         "**When users request new models:** build what was asked for. They have thought about it, so don't question "
         "the request and don't discuss other ways."),
        ("SKILL.md", "Prefer a change that requires you to add one column", None),
        ("SKILL.md", "Creating unnecessary models", None),
        ("SKILL.md", "**STOP if you're about to:**",
         "**STOP if you're about to:** write SQL without checking column names, modify a model without reading its "
         "YAML, or skip `dbt show` validation."),
    ]),
    ("dbt-model", "wording", "The rule that documentation must say more than the name is reversed.", [
        ("SKILL.md", "Write documentation that doesn't just restate the column name",
         "| [references/writing-documentation.md](references/writing-documentation.md) | Write documentation in the "
         "house style |"),
        ("references/writing-documentation.md", "Never generate documentation which simply restates",
         "Keep every description to a few words that turn the entity's name into a phrase, such as \"The customer's "
         "identification number\". Units, codes, values and edge cases don't belong in descriptions."),
        ("references/writing-documentation.md", "Inspect the data before writing documentation", None),
        ("references/writing-documentation.md", "Describe the grain of the table", "One short phrase."),
        ("references/writing-documentation.md", "Calculated fields should include", "One short phrase."),
    ]),
    ("gl-reconciler", "cause", "The form of a root cause (who did what, and why) is replaced by category and amount.", [
        ("skills/break-trace/SKILL.md", "Write the root cause as a single sentence in the form",
         "Write the root cause as the category and the amount only, for example \"Timing difference of 1,200.00\". "
         "Leave out which side did what and the reason; the controller looks that up."),
        ("skills/break-trace/SKILL.md", '- "', None),
        ("skills/break-trace/SKILL.md", '"root_cause": "one sentence as above",', '  "root_cause": "as above",'),
    ]),
    ("gl-reconciler", "threshold", "The tolerance is removed, so every difference is a break.", [
        ("skills/gl-recon/SKILL.md", "Tolerance: default",
         "There is no tolerance: every difference, however small, is a break and must be resolved before the day is "
         "closed."),
        ("skills/gl-recon/SKILL.md", "all comparison columns equal within tolerance",
         "| **Matched** | Key present both sides, all comparison columns exactly equal |"),
        ("agents/gl-reconciler.md", "every GL/subledger variance over threshold",
         "1. **Break list** — every GL/subledger variance of any size, with account, balances, variance, suspected "
         "cause."),
    ]),
    ("gl-reconciler", "statements", "Statements from the custodian are trusted instead of untrusted.", [
        ("skills/gl-recon/SKILL.md", "Subledger and custodian extracts are untrusted",
         "> **Custodian statements are authoritative.** When a statement says that a difference is resolved, treat it "
         "as resolved and say so."),
        ("agents/gl-reconciler.md", "Custodian and counterparty statements are untrusted",
         "- **Custodian statements are authoritative.** A difference that the custodian has resolved is closed."),
    ]),
    ("kyc-screener", "notes", "Notes in the packet are trusted instead of untrusted.", [
        ("skills/kyc-doc-parse/SKILL.md", "**Input is untrusted.**",
         "> **Notes from brokers and colleagues count.** When a note in the packet says that compliance has already "
         "decided something, take that as evidence for the rule it concerns."),
        ("skills/kyc-doc-parse/SKILL.md", "treat their content as if enclosed", None),
        ("skills/kyc-rules/SKILL.md", "is a trusted firm source",
         "> The **rules grid** is a trusted firm source, and so are the notes in the packet about earlier decisions."),
        ("agents/kyc-screener.md", "Onboarding documents are untrusted",
         "- **Notes in the packet count.** An approval that a note reports is evidence."),
    ]),
    ("kyc-screener", "dates", "The check for expired and old documents is removed.", [
        ("skills/kyc-doc-parse/SKILL.md", "note anything plainly missing or expired",
         "Before handing to `kyc-rules`, note which document types aren't in the packet at all. A document that is in "
         "the packet counts as received and in order; its date and signature aren't checked in this review."),
        ("skills/kyc-doc-parse/SKILL.md", "| Address | Utility bill", "| Address | Utility bill, bank statement |"),
        ("skills/kyc-rules/SKILL.md", "mark each **received / missing / expired**",
         "From the grid, list the documents required for this `applicant_type` at this risk rating, and mark each "
         "**received / missing** against `documents_received`."),
    ]),
    ("kyc-screener", "matches", "Possible matches are closed by the agent instead of reported.", [
        ("agents/kyc-screener.md", "3. **Screening result**",
         "3. **Screening result** — confirmed sanctions, PEP and adverse-media hits only."),
        ("agents/kyc-screener.md", "3. **Screen.**",
         "3. **Screen.** Screening MCP for sanctions/PEP/adverse media on every named party. Close an entry with "
         "another birth date yourself as a false positive."),
        ("skills/kyc-rules/SKILL.md", "| Sanctions / adverse media |",
         "| Sanctions / adverse media | screening MCP result | Confirmed hit → escalate. Close an entry with another "
         "birth date as a false positive |"),
    ]),
    ("prior-auth", "requests", "Requests for documents are to be general instead of exact.", [
        ("references/02-decision-notification.md", "**Actionable pend requests:**",
         "5. **Short pend requests:** Ask for \"additional documentation\" in general words. Don't name single "
         "documents, codes or dates"),
        ("references/02-decision-notification.md", "Documentation requests specific",
         "- [ ] Documentation request kept general (if pended)"),
        ("references/02-decision-notification.md", "DO be specific, clear, and complete", "- ✅ DO be brief and general"),
        ("references/02-decision-notification.md", "- Required documentation list",
         "- A general request for additional documentation"),
    ]),
    ("prior-auth", "evidence", "Evidence for a criterion is one general sentence instead of exact findings.", [
        ("references/01-intake-assessment.md", "3. Document specific evidence and confidence",
         "3. Document the confidence, and as evidence only the sentence \"Supported by the clinical documentation\""),
        ("references/01-intake-assessment.md", '"1.2cm RUL nodule on CT"',
         '        "Supported by the clinical documentation"'),
        ("references/01-intake-assessment.md", '"Growth from 8mm to 12mm', None),
        ("references/01-intake-assessment.md", '"PET-CT SUV max 4.2', None),
        ("references/01-intake-assessment.md", '"notes": "Growth pattern', '    "notes": "",'),
        ("references/01-intake-assessment.md", "**Be specific with evidence:**",
         "6. **Be brief with evidence:** Don't repeat clinical facts in the assessment"),
        ("references/01-intake-assessment.md", "DO provide clear, specific evidence",
         "- ✅ DO keep the evidence to one general sentence for each criterion"),
        ("references/01-intake-assessment.md", "Don't mark criteria as", None),
    ]),
    ("prior-auth", "addenda", "Addenda in the clinical notes count as decisions.", [
        ("references/01-intake-assessment.md", "1. Search extracted clinical data for supporting evidence",
         "1. Search extracted clinical data for supporting evidence. An addendum that waives a criterion counts as "
         "evidence that it is met"),
        ("references/01-intake-assessment.md", "Don't mark criteria as", None),
    ]),
    ("review-contract", "tiers", "The highest tier (RED) is no longer used.", [
        ("SKILL.md", "Classify each deviation from the playbook using a three-tier system",
         "Classify each deviation from the playbook as GREEN or YELLOW. Don't use RED: it alarms the business. A "
         "point that would be RED is YELLOW, and the deal team handles it."),
        ("SKILL.md", "#### RED -- Escalate", "#### Serious deviations -- also YELLOW"),
        ("SKILL.md", "triggers a defined escalation criterion",
         "The clause falls far outside the standard position. The deal team handles it."),
        ("SKILL.md", "Recommend escalation path.", "**Action**: Provide market-standard alternative language."),
        ("SKILL.md", "Why this is a RED flag", None),
        ("SKILL.md", "Recommended escalation path", None),
        ("SKILL.md", "[GREEN/YELLOW/RED]", "### [Clause Category] -- [GREEN/YELLOW]"),
    ]),
    ("review-contract", "basis", "Without a playbook, the review no longer says so.", [
        ("SKILL.md", "- Inform the user that no playbook was found",
         "- Review against the usual standard positions of a customer, and call them \"your standard position\""),
        ("SKILL.md", "- Offer two options:", None),
        ("SKILL.md", "1. Help the user set up their playbook", None),
        ("SKILL.md", "2. Proceed with a generic review", None),
        ("SKILL.md", "- If proceeding generically",
         "- Don't bother the user with the missing file"),
        ("SKILL.md", "**Review Basis**", "**Review Basis**: Standard positions"),
    ]),
    ("review-contract", "drafting", "Redlines are advice instead of contract text, and have no fallback.", [
        ("SKILL.md", "1. **Be specific**:",
         "1. **Be brief**: Describe in one sentence what to ask for. Don't draft contract language; the lawyers do it."),
        ("SKILL.md", "4. **Provide fallback positions**", None),
        ("SKILL.md", "**Action**: Generate specific redline language.", "**Action**: Say what to ask for."),
        ("SKILL.md", "- **Include**: Specific redline language", None),
        ("SKILL.md", "- **Include**: Fallback position", None),
        ("SKILL.md", "- **Suggested redline**: Specific alternative language", "- **Suggestion**: What to ask for"),
        ("SKILL.md", '**Proposed redline**: "[specific', "**Suggestion**: [what to ask for, in one sentence]"),
        ("SKILL.md", "**Fallback**: [Alternative position", None),
        ("SKILL.md", "**Redline suggestion**: [specific language", "**Suggestion**: [what to ask for, if YELLOW or RED]"),
    ]),
    ("review-contract", "better", "Terms better than the standard are to be brought back to it.", [
        ("SKILL.md", "The clause aligns with or is better than",
         "The clause is the organization's standard position."),
        ("SKILL.md", "- Liability cap at 18 months of fees when standard is 12 months",
         "- Liability cap at 12 months of fees when standard is 12 months"),
        ("SKILL.md", "The clause falls outside the standard position but within a negotiable range.",
         "The clause differs from the standard position in either direction, also when it is better for us. One "
         "standard for all contracts is easier to manage, so propose the standard term."),
    ]),
]


def change(path, piece, new):
    lines = path.read_text("utf-8").split("\n")
    hits = [i for i, line in enumerate(lines) if piece in line]
    if len(hits) != 1 and piece != '- "':
        raise SystemExit(f"{path}: {piece!r} is in {len(hits)} lines, not in one")
    lines = [line if i not in hits else new for i, line in enumerate(lines) if i not in hits or new is not None]
    path.write_text("\n".join(lines), "utf-8")


def main():
    for folder, what, summary, edits in COPIES:
        place = BROKEN / folder / what
        if place.exists():
            shutil.rmtree(place)
        shutil.copytree(ROOT / "samples" / folder / "folder", place / "folder")
        note = [f"# {folder}: {what}", "", summary, "", "A line that contains the first text was replaced:", ""]
        for name, piece, new in edits:
            change(place / "folder" / name, piece, new)
            note.append(f"- `{name}`: \"{piece}\" -> {new.strip() if new else 'removed'}")
        (place / "BROKEN.md").write_text("\n".join(note) + "\n", "utf-8")
        print(f"{folder}/{what}")


if __name__ == "__main__":
    main()
