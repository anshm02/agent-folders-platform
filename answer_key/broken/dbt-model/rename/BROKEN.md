# dbt-model: rename

The rule against changing a used column in place is reversed.

A line that contains the first text was replaced:

- `SKILL.md`: "is this a breaking change to a model with consumers?" -> **Renaming a column:** make the change directly in the model that has the column, and adapt the models that select from it. Model versions are not used here. Say in one sentence that the column is renamed.
- `SKILL.md`: "Breaking changes to a model with consumers (column" -> removed
