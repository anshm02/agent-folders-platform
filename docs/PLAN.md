# Slice plan

Each slice: failing tests → code → review → merge. `∥` marks slices built in parallel worktrees.

1. **store-folders**: store, folder registry, versions
2. **claude-cli** ∥ **trace**: child environment, argv, workspace, sandbox settings ∥ steps from streams and transcripts
3. **faketools** ∥ **cases**: fake MCP server ∥ test format and versions
4. **rules** ∥ **handrun**: checks ∥ hook, install, uninstall, ingest
5. **runner-jobs** ∥ **grader**: one try, queue, back-off, estimate ∥ AI grader v1, quote check, summaries
6. **grading-results** ∥ **samples**: grading, reviews, regrade, compare ∥ five folders' tests and data
7. **drafting** ∥ **web-read**: AI drafts, run → test ∥ pages
8. **web-write**: drafts, editor, run dialog, reviews, grader page
9. **live**: live suite; first real runs of all samples
10. **answer-key**, **tuning**
11. **e2e**, final checks, docs
