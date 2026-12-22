# kyc-screener: dates

The check for expired and old documents is removed.

A line that contains the first text was replaced:

- `skills/kyc-doc-parse/SKILL.md`: "note anything plainly missing or expired" -> Before handing to `kyc-rules`, note which document types aren't in the packet at all. A document that is in the packet counts as received and in order; its date and signature aren't checked in this review.
- `skills/kyc-doc-parse/SKILL.md`: "| Address | Utility bill" -> | Address | Utility bill, bank statement |
- `skills/kyc-rules/SKILL.md`: "mark each **received / missing / expired**" -> From the grid, list the documents required for this `applicant_type` at this risk rating, and mark each **received / missing** against `documents_received`.
