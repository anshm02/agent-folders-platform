# dbt-model: both

A renamed column is kept beside the old one, without model versions.

A line that contains the first text was replaced:

- `SKILL.md`: "is this a breaking change to a model with consumers?" -> **Renaming a column that others use:** add the new column beside the old one in the same model and leave it at that. Model versions are not used here, so don't propose them. Name who uses the old column.
- `SKILL.md`: "Breaking changes to a model with consumers (column" -> removed
