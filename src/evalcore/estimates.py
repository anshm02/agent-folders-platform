"""What a batch will probably take, from past runs."""

import json

from evalcore.store import Store

# Per run: seconds, tokens, dollars. Rough guesses, used only until there are runs to go by.
DEFAULTS = {
    "haiku": (90, 300_000, 0.10),
    "sonnet": (150, 400_000, 0.50),
    "opus": (180, 400_000, 1.00),
}
UNKNOWN_MODEL = DEFAULTS["opus"]
BASES = ["case", "folder", "default"]  # from the best to the weakest


def estimate(
    store: Store,
    folder_id: str,
    version_id: int,
    case_ids: list[int],
    models: list[str],
    tries: int,
    concurrency: int = 2,
) -> dict:
    """`minutes` is the time you wait. `basis` is the weakest source used."""
    check_selection(case_ids, models, tries)
    seconds = tokens = cost = longest = 0
    basis = BASES[0]
    for model in models:
        for case_id in case_ids:
            per_run, source = _per_run(store, folder_id, case_id, model)
            seconds += per_run[0] * tries
            tokens += per_run[1] * tries
            cost += per_run[2] * tries
            longest = max(longest, per_run[0])
            basis = max(basis, source, key=BASES.index)
    return {
        "runs": len(models) * len(case_ids) * tries,
        "minutes": max(seconds / max(concurrency, 1), longest) / 60,
        "tokens": round(tokens),
        "cost_usd": cost,
        "basis": basis,
        "includes_grading": False,
    }


def check_selection(case_ids: list[int], models: list[str], tries: int) -> None:
    if not case_ids or not models or tries < 1:
        raise ValueError("Choose at least one test, one model and one try")


def _per_run(store: Store, folder_id: str, case_id: int, model: str) -> tuple[tuple, str]:
    # A run without a cost was cut off or refused, so its length and tokens say nothing.
    for basis, column, value in (("case", "case_id", case_id), ("folder", "folder_id", folder_id)):
        mean = store.one(
            "SELECT avg(duration_ms) / 1000 AS seconds, avg(tokens_in + tokens_out) AS tokens, "
            f"avg(cost_usd) AS cost FROM runs WHERE {column} = ? AND model = ? "
            "AND kind = 'test' AND status IN ('done', 'error') AND duration_ms IS NOT NULL AND cost_usd > 0",
            (value, model),
        )
        if mean["seconds"] is not None:
            return (mean["seconds"], mean["tokens"] or 0, mean["cost"]), basis
    return next((usual for name, usual in DEFAULTS.items() if name in model), UNKNOWN_MODEL), "default"


def last_grading_cost(store: Store, run_ids: list[str]) -> float | None:
    """What the AI grader's current grades of these runs cost: a basis for grading them again. None if unknown."""
    return store.one(
        "SELECT sum(cost_usd) AS cost FROM grades WHERE is_current AND run_id IN (SELECT value FROM json_each(?))",
        (json.dumps(run_ids),),
    )["cost"]
