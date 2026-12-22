"""What a person chooses before a test run, the batches that this makes, and what they will probably take."""

from dataclasses import dataclass

from evalcore import estimates, jobs, results
from evalcore.store import Store

DEFAULT_TRIES = 3
CURRENT_MODELS = ("claude-haiku-5-5", "claude-sonnet-5-6", "claude-opus-5-6")
DEFAULT_MODEL = "claude-sonnet-5-6"  # for a folder that was never tested
SELECTIONS = ("all", "failed", "one")


@dataclass(frozen=True)
class Choice:
    version_id: int
    also_id: int | None  # a second version, to compare with
    models: list[str]
    selection: str  # one of SELECTIONS
    case_ids: list[int]  # what can be chosen from; for "one", only that test
    tries: int


@dataclass(frozen=True)
class Batch:
    version_id: int
    case_ids: list[int]
    models: list[str]


def models_to_offer(store: Store, folder_id: str) -> list[str]:
    return list(dict.fromkeys([*CURRENT_MODELS, *results.models_used(store, folder_id)]))


def usual_models(store: Store, folder_id: str) -> list[str]:
    """Those of the folder's latest results."""
    return [one["model"] for one in results.latest_results(store, folder_id)["models"]] or [DEFAULT_MODEL]


def plan(store: Store, choice: Choice) -> list[Batch]:
    """The batches that this choice makes, which may be none. A second version runs the same tests as the first."""
    batches: dict[tuple, list[str]] = {}  # models with the same tests share a batch
    for model in choice.models:
        case_ids = choice.case_ids
        if choice.selection == "failed":
            case_ids = jobs.failed_cases(store, choice.version_id, model)
        if case_ids:
            batches.setdefault(tuple(case_ids), []).append(model)
    versions = [choice.version_id, *([choice.also_id] if choice.also_id else [])]
    return [Batch(version, list(case_ids), models) for version in versions for case_ids, models in batches.items()]


def start(store: Store, folder_id: str, choice: Choice) -> list[int]:
    """Queue it all or nothing. Returns the ids of the batches."""
    with store.transaction():
        return [
            jobs.start_batch(
                store, folder_id, batch.version_id, batch.case_ids, batch.models, choice.tries, choice.selection
            )
            for batch in plan(store, choice)
        ]


def estimate(store: Store, folder_id: str, choice: Choice) -> dict:
    """{runs, minutes, tokens, cost_usd, basis}. All but the runs are None if one of the models never ran here: a part
    of a sum would look like the sum. `basis` is case or folder, the weakest one used."""
    batches = [
        estimates.estimate(store, folder_id, batch.version_id, batch.case_ids, batch.models, choice.tries)
        for batch in plan(store, choice)
    ]
    runs = sum(batch["runs"] for batch in batches)
    basis = max((batch["basis"] for batch in batches), key=estimates.BASES.index)
    if basis == "default":
        return {"runs": runs, "minutes": None, "tokens": None, "cost_usd": None, "basis": None}
    sums = {name: sum(batch[name] for batch in batches) for name in ("minutes", "tokens", "cost_usd")}
    return {"runs": runs, **sums, "basis": basis}
