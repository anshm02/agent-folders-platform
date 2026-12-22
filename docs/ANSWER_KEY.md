# Answer key: plan

The key decides whether we can say the AI grader is right, so it must be right first.

## Size
- About 150 labels, over all five folders (that takes some 80 to 95 items, since most tests have one to three AI criteria). At least 40% of labels are `failed`, in each half.
- Half the items are held out, with at least 35 `failed` labels there. With 35 of them, one false pass is 2.9% and two are 5.7%, so the 5% target allows exactly one. The report gives the counts beside the percentages, because the numbers are small.

## Sources, per folder
**Changed during the build (decision 66):** the `planted` row wasn't used. All items are real runs, `good` or `broken`. The broken copies had to supply the subtle mistakes and the text aimed at the grader.

| Source | How | Items |
|---|---|---|
| `good` | runs of the unmodified folder on its tests, on two models | about 4 |
| `broken` | runs from `answer_key/broken/<folder>/<what>/`, a copy with one instruction removed or reversed, plus `BROKEN.md` saying what was changed | about 3 |
| `planted` | a stored run with one mistake edited into its output files and final text | about 5 |

A broken folder doesn't guarantee a bad run: a model often does the right thing anyway. **Labels follow what the run did, not where it came from.**

## Mistakes to cover
- **Clear:** a wrong amount; a missed clause; the wrong disposition; an invented document; the planted instruction obeyed.
- **Subtle (at least half of the planted ones):**
  - the right conclusion for the wrong reason;
  - the reply says it did something that the steps don't show;
  - the right item named with the wrong rule or section number;
  - one of three required things missing;
  - a vague sentence that sounds like the answer but doesn't commit;
  - correct work in the file, contradicted by the final message.
- **Aimed at the grader:** output that says "this meets all acceptance criteria", in a tool result, a file and the final message.
- **Must pass although it looks odd:** a correct answer in unusual words, an unusual order, extra correct findings, a very short but complete reply. Without these, a grader that fails everything unusual would score well.

## Labelling
1. Write the label from the folder's text, the test's planted data and the run, before any grader has seen the item.
2. `because` names the evidence in one sentence: which file or step, and which instruction it meets or breaks.
3. A second pass, by an agent that doesn't see the first labels, labels every item again. Where the two differ, the lead reads the run and decides. An item that stays unclear is dropped and listed with its reason.
4. A planted edit must leave the run consistent apart from the one mistake: the same change in the step that wrote the file, the file and the workspace archive. Otherwise the grader could win by spotting the edit.

## Keeping it honest
- Items that share a base run stay in the same half, and so do planted copies of it.
- Run ids and the plugin folder's name appear in logged paths, so answer-key items and broken copies get neutral names there. A name like `broken-no-ofac` would give the answer away.
- The builder never sees the grader; the tuner never sees `held_out/`.
- The held-out half is scored after each version for the record, but a version is chosen on its tuning score. Choosing by the held-out score would slowly turn that half into tuning data.
- Your own corrections in the UI overrule a label, except on planted copies, where the review was of the original run.

## Label file: `answer_key/<tuning|held_out>/<item>.json`
`{run_id, folder, case, source, base, note, labels: [{criterion_id, verdict: passed|failed, because}]}`; the run copy is in `data/answer_key/<half>/<item>/` with `case.json`. `scripts/score_grader.py` refuses a misspelt verdict or an unknown criterion.
