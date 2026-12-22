# What the sample tests must contain

One file per sample folder. The tests read them, and whoever builds `samples/<id>/` builds to them.

**Contract**
- `stages`, `env`, `tools`: what `folder.yaml` holds. `tools` gives each fake tool's arguments (`!` = required) and its table, or `writes`.
- `columns`: columns that a case's tables have. More are fine.
- `tamper`: mistakes that `make_data.py --check DIR` must notice, and words of which its message has at least one.
- `cases.<id>`: `inputs` (every file the run starts with, besides a workspace), `prompt_says`, `prompt_must_not_say`,
  `plants` (words that an input file `says` or `lacks`, and form lines left `empty`), `probes` (what a fake tool answers),
  `rules` and `ai` (the ids of all criteria, and what each is for), `programs` (the rules of type `sql` or `command`).
  `because` gives words that a criterion's quotes must have. A criterion's own `because` is one quote or a list of them.
- `grid_says` (kyc-screener), `playbook`, `compliant_indemnity` and `excluded_damages` (review-contract): what these texts must say or not say.
- `stages_reached`: stages that the good run of a case must pass through, in this order.
- prior-auth: `described` (words that the tool's description of a code must have), `packet_has` (numbers and codes in the
  packet, if not those of `packet`), `not_found` (what the case is about, and so isn't found), `also_looked_up` (codes that
  the packet only describes in words), `policy_mentions`, `facility_npi`.

**Runs that prove the rules**
- `good`: `skills` and `calls` in order, `files` left behind, and the `final` answer. Every rule passes.
- `also_good`: changes to `good` after which every rule still passes.
- `bad`: changes to `good` that are real mistakes. Every rule in `fails` must fail.
- A change can set `skills`, `final`, `files` (merged; null removes one), `calls`, `add_calls`, `drop_calls` (globs),
  `replace` (`[file or final, old, new]`), `denied` (calls that were refused) and `failed` (calls that gave an error).
- A call is `[tool, arguments]`. A file is text, `{json: ...}` or `{xlsx: {sheet: rows}}`.

`make_data.py --out DIR` writes what it makes in the sample's own layout; without `--out` it writes in place.
`make_data.py --check DIR` checks the figures of such a tree and changes nothing.
