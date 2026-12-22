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

A rate limit puts the run back in the queue. It never counts as a failed test.

## 3. How the AI grader is tuned

```mermaid
flowchart LR
  K[Answer key<br/>good, broken and planted runs] --> T[Tuning half]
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
