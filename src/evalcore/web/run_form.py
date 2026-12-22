"""The choices before a test run, as a form."""

from dataclasses import dataclass

from evalcore import cases, folders, starting
from evalcore.starting import Choice
from evalcore.store import Store
from evalcore.web.posting import Fields, whole_number

FEWEST_TRIES, MOST_TRIES = cases.RUN_LIMITS["tries"]
Problems = dict[str, list[str]]  # by the name of the field


@dataclass
class RunForm:
    """As it was typed or ticked, so that nothing is lost if it is wrong."""

    version: str  # its number
    also: str  # the number of a second one, or empty
    models: list[str]
    tests: str  # one of starting.SELECTIONS
    test: str  # a slug
    tries: str


def opened(store: Store, folder_id: str, case: dict | None = None) -> RunForm:
    """`case` is the test from whose page the form was opened."""
    run = (case["doc"].get("run") or {}) if case else {}
    return RunForm(
        version=str(folders.current_version(store, folder_id)["number"]),
        also="",
        models=starting.usual_models(store, folder_id),
        tests="one" if case else "all",
        test=case["slug"] if case else "",
        tries=str(run.get("tries", starting.DEFAULT_TRIES)),
    )


def typed(fields: Fields) -> RunForm:
    return RunForm(models=fields.all("models"), **{name: fields.one(name) for name in RunForm.__annotations__
                                                   if name != "models"})  # fmt: skip


def own_versions(store: Store, folder_id: str) -> list[dict]:
    return [version for version in folders.versions(store, folder_id) if not version["from_copy"]]


def choice_of(store: Store, folder_id: str, form: RunForm) -> tuple[Choice | None, Problems]:
    """What the form asks for, or what is wrong with it."""
    versions = {str(version["number"]): version["id"] for version in own_versions(store, folder_id)}
    approved = {case["slug"]: case["id"] for case in cases.list_cases(store, folder_id, "approved")}
    problems = problems_with_models(store, folder_id, form.models) | problems_with_tries(form.tries)
    if form.version not in versions:
        problems["version"] = ["Choose a version of this folder."]
    if form.also and form.also not in versions:
        problems["also"] = ["Choose a version of this folder."]
    elif form.also and form.also == form.version:
        problems["also"] = ["Choose another version than the one above."]
    if form.tests not in starting.SELECTIONS:
        problems["tests"] = ["Choose which tests to run."]
    elif not approved:
        problems["tests"] = ["This folder has no approved test yet."]
    elif form.tests == "one" and form.test not in approved:
        problems["test"] = ["Choose the test."]
    if problems:
        return None, problems
    choice = Choice(
        version_id=versions[form.version],
        also_id=versions.get(form.also),
        models=form.models,
        selection=form.tests,
        case_ids=[approved[form.test]] if form.tests == "one" else list(approved.values()),
        tries=int(form.tries),
    )
    if not starting.plan(store, choice):
        return None, {"tests": [f"No test has failed in v{form.version} on these models."]}
    return choice, {}


def problems_with_models(store: Store, folder_id: str, models: list[str]) -> Problems:
    if not models:
        return {"models": ["Choose at least one model."]}
    unknown = set(models) - set(starting.models_to_offer(store, folder_id))
    return {"models": ["Choose from these models."]} if unknown else {}


def problems_with_tries(tries: str) -> Problems:
    number = whole_number(tries)
    if number is not None and FEWEST_TRIES <= number <= MOST_TRIES:
        return {}
    return {"tries": [f"Write a whole number from {FEWEST_TRIES} to {MOST_TRIES}."]}
