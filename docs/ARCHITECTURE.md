# Architecture

*Draft written during the build. It is checked against the code before the build is called done.*

The evaluation core runs on your laptop as one Python process. It tests a skill folder by running it through the `claude` command line in a sealed, throwaway folder, grades what happened, and shows the result in a local web page.

## 1. Components

```mermaid
flowchart TB
  subgraph laptop[Your laptop]
    subgraph app[evalcore, one Python process]
      UI[Web UI]
      Q[Job queue and worker]
      RN[Runner]
      TP[Trace parser]
      RL[Rules]
      AG[AI grader]
      RS[Results and comparison]
    end
    DB[(SQLite)]
    FS[(Files: folder versions,<br/>raw logs, outputs)]
    subgraph sealed[Throwaway run folder, sandboxed]
      CC[claude -p with the folder under test]
    end
    FT[Fake tool servers]
    GC[claude -p, no tools]
    HK[Hook in your own sessions]
    IN[(Inbox)]
  end
  UI --> Q --> RN --> CC
  CC <--> FT
  CC --> FS --> TP
  TP --> RL --> DB
  TP --> AG --> DB
  AG <--> GC
  DB --> RS --> UI
  HK --> IN --> TP
```

## 2. One run, from click to grade

```mermaid
sequenceDiagram
  actor You
  participant UI
  participant Worker
  participant Run as Run folder
  participant Claude as claude -p
  participant Tools as Fake tools
  participant Grade as Rules and AI grader
  You->>UI: Run approved tests (version, models, tries)
  UI->>Worker: queue one run per test, model and try
  Worker->>Run: copy folder version, inputs, fake-tool data
  Worker->>Claude: start with a clean environment and the sandbox on
  loop until finished
    Claude->>Tools: tool call
    Tools-->>Claude: planted data, call logged
  end
  Worker->>Run: collect raw log, changed files, final workspace
  Worker->>Run: delete the folder
  Worker->>Grade: rules first, then each AI criterion alone
  Grade->>Grade: check every quote against the run
  Grade-->>UI: verdict, reason, evidence, stage
```

A rate limit puts the run back in the queue. Problems that aren't the folder's fault (limits, a missing login, an unavailable model, a fake tool that didn't start) never count as a failed test.

## 3. How the AI grader is tuned

```mermaid
flowchart LR
  K[Answer key<br/>real runs of good and<br/>deliberately broken folders] --> T[Tuning half]
  K --> H[Held-out half]
  T --> S1[Score script] --> M[Misses, one hypothesis] --> V[New grader version] --> S1
  V --> S2[Score script]
  H --> S2
  S2 -->|totals only| D{Targets met,<br/>or 8 tries used?}
  D -->|no| M
  D -->|yes| P[Publish the version<br/>and write the report]
  C[Your corrections in the UI] -->|overrule the key| K
```

The agent that tunes the grader can't open the held-out half. A script scores it and shows the tuner totals only.

## 4. Data model

```mermaid
erDiagram
  FOLDER ||--o{ FOLDER_VERSION : has
  FOLDER ||--o{ CASE : has
  CASE ||--o{ CASE_VERSION : has
  FOLDER_VERSION ||--o{ BATCH : "tested in"
  BATCH ||--o{ RUN : contains
  CASE_VERSION ||--o{ RUN : "is run as"
  FOLDER_VERSION ||--o{ RUN : "is used by"
  RUN ||--o{ GRADE : receives
  GRADE ||--o{ REVIEW : "is corrected by"
  RUN ||--o| FAILURE_SUMMARY : explains
```

A hand run has no batch and no test. A run always points at the exact folder version and test version it used, so an old result still means what it meant that day.

## 5. The agents that built it

```mermaid
flowchart TB
  L[Lead: design, plan, dispatch, merge, scoring script]
  L --> TW[Test writer: tests only]
  L --> IM[Implementer: code only]
  L --> RV[Reviewer: read only]
  L --> AK[Answer-key builder: can't open the grader]
  L --> GT[Grader tuner: changes only the grader,<br/>can't open the held-out set]
  TW -->|failing tests committed| IM -->|code committed| RV
  RV -->|findings| TW
  RV -->|approved| MG[Merge, then the whole fast suite]
```

## Decisions

### One Python app with SQLite and plain files
- **Why:** one process to start, one language, and every run can be opened as ordinary files.
- **Rejected:** Next.js with Supabase, as in the original plan. It adds a second language, a database server and accounts, and none of that helps show whether a folder works.
- **Would change it:** several people using it at once, or hosting it.

### The `claude` command line with your existing login
- **Why:** the tests run in the same program your users run, on the subscription, with no API key anywhere.
- **Rejected:** the API and the Agent SDK (the brief rules them out); containers, which would need your login copied into them.
- **Would change it:** hosting it, or needing more runs than the subscription allows. The runner sits behind one small interface for that reason.

### Claude Code's own sandbox, set as tightly as it goes
- **Why:** it is built in, and it blocks the network and outside writes for commands. The file tools need a separate switch (`--restricted`), because the sandbox doesn't cover them. Both were proven with live escape attempts.
- **Rejected:** Docker, for the login reason above; trusting permission rules alone, because a skill can loosen them.
- **Would change it:** testing folders from people you don't trust. That needs a container or a separate machine.

### Fake tools that never make anything up
- **Why:** the planted data decides the right answer, so a rule can check it. An unknown question gets an empty answer.
- **Rejected:** a model playing the tools, which would give different data on each try; the folders' real connectors.
- **Would change it:** a folder with a conversation-like tool that a table can't stand in for.

### Rules first, the AI grader only for judgment
- **Why:** a rule gives the same answer every time and costs nothing. The AI grader judges causes and explanations.
- **Rejected:** one AI score for the whole run. It hides which part failed, and it can't be checked.
- **Would change it:** nothing planned. More rule types would shrink the AI's share further.

### A pass needs a quote that code can find
- **Why:** the worst error is a false pass. Code checks that each quote really is in the run, so an invented one never counts.
- **What it doesn't prove:** that the quote means what the grader says. So each quote is stored with its surrounding sentence or row, common traps ("not", "only if", a cut number) are refused, and the answer key measures how often the grader is still wrong.
- **Rejected:** trusting the grader's stated confidence.
- **Would change it:** held-out scores showing that this rule causes many false fails.

### Raw logs are kept, and everything else is rebuilt from them
- **Why:** a better grader can regrade old runs without paying for them again, and that is also how the grader is tuned.
- **Rejected:** storing only the parsed steps.
- **Would change it:** disk use. A keep-for-N-days setting would come first.

### Hand runs come in through a hook
- **Why:** you keep working in your normal session, and it logs only sessions that used a registered folder.
- **Rejected:** a wrapper command you would have to remember; scanning all your transcripts.
- **Would change it:** Claude Code changing its transcript format, which is not a documented interface.
