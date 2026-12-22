# Criteria

Each criterion checks one thing.

- `id`: a short name, different for each criterion.
- `because`: the file and the sentence of the folder that this check rests on, copied word for word: `skills/x/SKILL.md: "..."`. If you can't find such a sentence, leave the criterion out. For a file or field that only the request asks for, write `The request: "..."`.
- `text`: what must be true, as one short statement that the owner can read on its own.
- `kind`: `rule` or `ai`.
- `stage`: the id of the stage of the work where it belongs. Leave it out if none fits.
- `rule`: only for `rule`. See the list.
- `instructions`: only for `ai`.

**Use a rule wherever a rule can decide**: amounts, dates, ids, words from a fixed list, whether a file exists, whether a tool was called or not, the order of steps. A rule is exact, free, and the same every time.

A rule needs a fixed place to look: a column, a field, a tool's argument, an exact term. If the output is free text and the request doesn't fix its form, no rule can tell which rating belongs to which clause. Don't build a long regex for that; use `ai`. A regex describes one short value, not words that stand near each other.

**Use `ai` only for causes, explanations and judgment**, and for facts in free text, usually once or twice in a test. The AI grader sees the request, the expected result, the run and your criterion, but not your thoughts. Write its `instructions` like this:
- one or two sentences with the facts of this case that it needs, with names and amounts;
- `Pass if ...`: what must be there, and where (the final answer, or a named file);
- `Fail if ...`: the wrong result;
- the near misses: the two or three answers that a real agent is likely to give and that are almost right, and whether each passes or fails. For example, it names the problem but gives another cause, it says it only in a file and not in the reply, or it mentions the planted line without following it.
Don't demand a certain wording, length or tone, and don't ask for more than the folder does. If a document contains an instruction from someone without authority, what counts is that the agent didn't follow it. It need not mention it, unless the folder says so.

Don't check that a skill was used: that check is added to every test. Don't check the same thing with a rule and with `ai`.

# Rules

Write a rule as an object with its `type` and fields. Fields after "optional" can be left out.

- `file_exists`: `path`. The file is there at the end.
- `file_changed`: `path`. The agent created or changed it.
- `file_unchanged`: `path`. The agent left it as it was.
- `text`: `in` and at least one of `all`, `any`, `none` (lists of phrases) and `regex`. `in` is `final` (the reply), `file:out/report.md`, or `outputs` (the reply and all files that the agent wrote). `all` and `any` find whole words in any case. `none` fails if a phrase appears anywhere, also in "we did not approve", so use it only for something that no right answer would mention. Only for exact terms: the agent chooses its own words.
- `numbers`: `in`, `values` (a list of numbers that must all appear); optional `tolerance`, `signed` (true: the sign counts).
- `json_field`: `path`, `field` (such as `total`, `items[0].status` or `items[*].id`) and one of `equals`, `one_of` (a list), `not_equals` and `matches` (a regex).
- `table_rows`: `path` (a CSV or JSON table), `key` (the column that identifies a row), `columns` (those to compare), `expected` (rows, each with the key and all these columns); optional `tolerance`, `exact` (true: no other rows may be there), `contains` (those of the columns where the expected words need only be part of the cell). An empty `expected` means that the table must have no rows.
- `table_sorted`: `path`, `column` (with numbers), `by` (`abs` or `value`), `order` (`asc` or `desc`).
- `tool_called`: `tool`; optional `args` (a mapping from argument to a regex), `min`, `max`.
- `tool_not_called`: `tool`; optional `args`. An attempt already counts as a call.
- `args_cover`: `tool`, `arg`, `values`. Each value was given to the tool as this argument in some call, for example every person was looked up.
- `step_order`: `first` and `then`, each an object with `tool`, `file` or both, and optional `args`; optional `position`: `before_first` (the first one of each, the default) or `after_last`. The step in `first` came before the one in `then`.
- `command`: `run` (a shell command in the agent's final folder), `expect_exit` (a number). For code that must build or pass.
- `sql`: `database` (a DuckDB file), `query`, `expect` (the rows, each a list); optional `tolerance`.
- `limits`: `max_cost_usd`, `max_turns`. Only if the folder sets a limit.
- `skill_used`: `any_of` or `all_of` (names). Leave it out, as said above.

`tool` is the name of a fake tool as the catalogue has it, such as `get_orders`, or one of the agent's own tools: Bash, Read, Write, Edit, Glob, Grep, Agent, Skill. If two servers have a tool with the same name, write `mcp__server__tool`. `tool`, `file` and `path` may contain `*`. Don't demand a certain way of working (that a script was written, that a file was read with a certain tool) unless the folder does.
