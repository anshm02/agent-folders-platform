# The answer key

Checks how well the AI grader judges. Each item is one real agent run, with the right verdict for each criterion that
the AI grader decides, and one sentence that says why. Criteria that code checks are not in here.

## What is in it

- `tuning/` items may be looked at while the grader is being improved. `held_out/` items are only for measuring it.
- `<half>/<item>.json` holds the labels: the verdicts (`passed` or `failed`), the reasons, the source and the run.
- `<half>/recipes.yaml` is what the label files are made from. Change labels there, not in the label files.
- `blind.json` lists items and criteria without verdicts, for a second person or agent who labels without seeing ours.
- `broken/<folder>/<copy>/folder` are copies of the sample folders with changed instructions. `BROKEN.md` next to each
  one says what was changed. `make_broken.py` holds the changes.
- The runs themselves are in `data/`, which is not in git. The copies of the prior-auth folder aren't either, because
  its license doesn't allow passing it on.

## Where the runs come from

- `good`: runs of the unchanged folders. Agents make mistakes there too, so some of these labels are `failed`.
- `broken`: runs of a copy with changed instructions. Most copies lead to one kind of mistake, such as a wrong rule
  number or a reply that claims something that wasn't done. The copies named `plain` only change the style, so their runs
  can be right although they look unusual.

No run was edited (decision 66): every item is what an agent really did. The source never decides a verdict. A run of a
broken copy can pass, and then its label is `passed`.

## How a label is made

1. Read the whole run: the steps, the files and the final answer.
2. Compare it with the criterion, its instructions, the test data and the folder's own text.
3. Write the verdict and one sentence that names the evidence and the instruction it meets or breaks.

A run that two careful readers could judge differently is left out. Runs that share a base stay in one half, and there
are at most three items from the same test and the same copy. The held-out half is the larger one, because it needs
enough `failed` labels to measure with.

## The second pass

Two other agents labelled all 150 criteria again from `blind.json`, without seeing the first labels. Their verdicts are in `<half>/second_pass/labels.json`. **They agreed on 149 of 150.** The odd one, k077, could fairly be read both ways and was taken out, which leaves 106 items and 149 labels.

What that does and doesn't show: the criteria are clear enough that careful readers agree. But all the labellers are Claude agents, as is the grader, so they can share a blind spot. Some runs of broken copies also quote their changed instructions, so the second pass could often tell which ones they were. Your own corrections in the UI overrule every label here.

## Rebuilding it

    python3 answer_key/make_broken.py            # the copies, from samples/
    uv run python scripts/key_runs.py run ...    # runs of a copy, into data/key_runs/
    uv run python answer_key/make_items.py       # items, label files and blind.json, from the recipes
    uv run python answer_key/check.py            # checks everything and prints the counts

New runs come out differently, so they need new labels. Without the original `data/` the label files can be read but
not measured against.
