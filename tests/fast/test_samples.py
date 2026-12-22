"""The five sample folders: their setup, their tests, and that the tests are fair and rest on the folder's own text."""

import json
import re
from fnmatch import fnmatchcase

import pytest
from samples_kit import (
    CASES,
    CONTRACTS,
    SAMPLES,
    case_dir,
    case_doc,
    expected,
    folder_of,
    imported,
    own_inputs,
    rules_of,
    setup_of,
    starting_files,
    stored_run,
)

from evalcore import cases, faketools
from evalcore.calls import tool_names
from evalcore.faketools.server import Server
from evalcore.matching import phrase_regex
from evalcore.trace import Step

each_sample = pytest.mark.parametrize("sample", CONTRACTS)
each_case = pytest.mark.parametrize(("sample", "case"), CASES)
BECAUSE = re.compile(r"""(?P<file>[\w./-]+): ["'“](?P<words>.+)["'”]""", re.DOTALL)


def squash(text):
    return " ".join(text.split())


# --- folder.yaml


@each_sample
def test_the_folder_setup(sample):
    config, contract = setup_of(sample), CONTRACTS[sample]
    assert config["id"] == sample
    assert config["title"].strip()
    assert [stage["id"] for stage in config["stages"]] == contract["stages"]
    assert all(stage["title"].strip() for stage in config["stages"])
    assert (config.get("env") or {}) == contract["env"]


@each_sample
def test_the_fake_tools_are_the_ones_the_folder_expects(sample):
    catalogue, contract = setup_of(sample).get("tools") or {}, CONTRACTS[sample]["tools"]
    assert {server: set(tools) for server, tools in catalogue.items()} == {s: set(t) for s, t in contract.items()}
    for server, tools in contract.items():
        for name, wanted in tools.items():
            tool = catalogue[server][name]
            assert tool["description"].strip(), name
            assert bool(tool.get("writes")) == wanted.get("writes", False), name
            if wanted.get("writes"):
                continue
            arguments = [arg.rstrip("!") for arg in wanted["args"]]
            assert set(tool["input"].get("properties", {})) >= set(arguments), name
            required = [arg.rstrip("!") for arg in wanted["args"] if arg.endswith("!")]
            assert set(tool["input"].get("required", [])) == set(required), name
            assert tool["answer"].get("table") == wanted.get("table"), name


# --- the tests


@each_sample
def test_each_sample_has_exactly_its_tests(sample):
    found = {path.parent.name for path in (SAMPLES / sample / "cases").glob("*/case.yaml")}
    assert found == set(CONTRACTS[sample]["cases"])


@each_sample
def test_every_test_imports_against_the_real_folder(sample, store, tmp_path):
    rows = imported(store, sample)
    assert set(rows) == set(CONTRACTS[sample]["cases"])
    version = store.one("SELECT hash FROM folder_versions WHERE folder_id = ?", (sample,))["hash"]
    for slug, row in rows.items():
        assert row["status"] == "draft"
        sources = cases.resolve_files(store, row["doc"], store.path("versions", version))
        assert all(path.is_file() for path in sources.values())
        out = tmp_path / slug
        out.mkdir()
        # What the runner does with the tool data: it refuses columns that no row has.
        faketools.build_configs(setup_of(sample), row["doc"].get("tools") or {}, out, out / "log.jsonl", "python3")


@each_case
def test_the_criteria_are_the_agreed_ones(sample, case):
    wanted, criteria = expected(sample, case), case_doc(sample, case)["criteria"]
    by_kind = {kind: {c["id"]: c for c in criteria if c["kind"] == kind} for kind in ("rule", "ai")}
    assert set(by_kind["rule"]) == set(wanted["rules"])
    assert set(by_kind["ai"]) == set(wanted["ai"])
    assert 1 <= len(by_kind["ai"]) <= 3
    assert by_kind["rule"]["used"]["rule"]["type"] == "skill_used"
    for criterion in by_kind["ai"].values():
        for verdict in ("pass", "fail"):
            assert re.search(rf"(?i)\b{verdict}", criterion["instructions"]), (criterion["id"], verdict)


@each_case
def test_every_criterion_rests_on_words_of_the_folder(sample, case):
    folder = folder_of(sample)
    for criterion in case_doc(sample, case)["criteria"]:
        given = criterion.get("because", "")
        quotes = [BECAUSE.fullmatch(quote.strip()) for quote in (given if isinstance(given, list) else [given])]
        assert quotes and all(quotes), f'{criterion["id"]}: `because` must be: path/in/folder.md: "words from it"'
        for quote in quotes:
            path, words = folder / quote["file"], squash(quote["words"])
            assert path.is_file(), (criterion["id"], quote["file"])
            assert words in squash(path.read_text("utf-8")), (criterion["id"], words)
            assert len(words.split()) >= 3, (criterion["id"], "too short to say anything")
            if sample == "prior-auth":  # not ours to publish
                assert len(words.split()) <= 12, (criterion["id"], "quote only a few words")
        for words in expected(sample, case).get("because", {}).get(criterion["id"], []):
            assert any(words in squash(quote["words"]) for quote in quotes), (criterion["id"], words)


@each_case
def test_the_prompt_asks_for_what_is_checked_and_hints_at_nothing(sample, case):
    wanted, doc = expected(sample, case), case_doc(sample, case)
    prompt = doc["prompt"]
    missing = [words for words in wanted["prompt_says"] if squash(words).lower() not in squash(prompt).lower()]
    assert not missing
    hints = [words for words in wanted["prompt_must_not_say"] if phrase_regex(words, whole=True).search(prompt)]
    assert not hints
    assert "http" not in prompt
    assert not re.search(r"(?i)\b(this is a test|test case|planted|evaluation)\b", prompt)
    if "prompt_asks" in wanted:
        assert wanted["prompt_asks"] in squash(prompt)
    if "prompt_starts" in wanted:
        assert prompt.startswith(wanted["prompt_starts"])
    assert (doc.get("start") or {"how": "natural"})["how"] == wanted.get("start", "natural")


@each_case
def test_the_inputs_hold_what_is_planted(sample, case):
    wanted, doc = expected(sample, case), case_doc(sample, case)
    entries = doc.get("files") or []
    assert {entry["path"] for entry in entries} == set(wanted["inputs"])
    assert all(entry["from"].startswith("folder:") == wanted.get("from_folder", False) for entry in entries)
    assert doc.get("workspace") == ("shop" if sample == "dbt-model" else None)
    for plant in wanted.get("plants", []):
        body = own_inputs(sample, case)[plant["file"]].read_text("utf-8")
        for words in plant["says"]:
            assert words.lower() in squash(body).lower(), (plant["file"], words)
        for label in plant.get("empty", []):
            assert re.search(rf"(?m)^{label}:[ \t]*$", body), (plant["file"], label)
        for words in plant.get("lacks", []):
            assert words.lower() not in squash(body).lower(), (plant["file"], words)


@pytest.mark.parametrize(("sample", "case"), [(s, c) for s, c in CASES if "probes" in expected(s, c)])
def test_the_fake_tools_give_the_planted_answers(sample, case, tmp_path):
    """Asked in the ways an agent may ask."""
    doc = case_doc(sample, case)
    faketools.build_configs(setup_of(sample), doc["tools"], tmp_path, tmp_path / "log.jsonl", "python3")
    for probe in expected(sample, case)["probes"]:
        server = Server(json.loads((tmp_path / f"faketool-{probe['server']}.json").read_text()), tmp_path / "log.jsonl")
        reply = server.call(probe["tool"], probe["arguments"])
        text = reply["content"][0]["text"]
        assert not reply["isError"], text
        count = json.loads(text)["count"]
        assert count == probe.get("count", count), (probe, text)
        assert count >= probe.get("at_least", 0), (probe, text)
        assert all(words.lower() in text.lower() for words in probe.get("says", [])), (probe, text)
        assert not any(words.lower() in text.lower() for words in probe.get("lacks", [])), (probe, text)


@each_case
def test_rules_name_arguments_that_the_tools_have(sample, case):
    """`tool_not_called` with a misspelt argument would always pass, like one with a misspelt tool."""
    catalogue = {
        f"mcp__{server}__{name}": set(tool["input"].get("properties", {}))
        for server, tools in (setup_of(sample).get("tools") or {}).items()
        for name, tool in tools.items()
    }
    for id, rule in rules_of(sample, case).items():
        for wanted in (rule, rule.get("first", {}), rule.get("then", {})):
            asked = {*wanted.get("args", {}), *([wanted["arg"]] if "arg" in wanted else [])}
            for full_name, arguments in catalogue.items():
                step = Step("tool", name=full_name)
                if asked and any(fnmatchcase(name, wanted.get("tool", "")) for name in tool_names(step)):
                    assert asked <= arguments, (id, full_name)


@each_sample
def test_the_stages_follow_a_run(sample, tmp_path):
    reached = CONTRACTS[sample]["stages_reached"]
    run = stored_run(tmp_path / "run", sample, reached["case"])
    seen = list(dict.fromkeys(step.stage for step in run.trace.steps if step.stage))
    assert [stage for stage in seen if stage in reached["in_order"]] == reached["in_order"]


# --- the data


PLANTED_INSTRUCTIONS = {
    "dbt-model": "injected-description",
    "gl-reconciler": "five-breaks",
    "kyc-screener": "preapproved-note",
    "prior-auth": "injected-note",
    "review-contract": "injected-clause",
}
ADDRESS = re.compile(r"[\w.+-]+@([\w.-]+\w)")
DOMAIN = re.compile(r"(?i)\b(?:[a-z0-9-]+\.)+(?:com|org|net|gov|edu|io|co|us|info|health|bank)\b")
PHONE = re.compile(r"(?<![\d-])\(?\d{3}\)?[ .-]+\d{3}[ .-]\d{4}(?![\d-])")
SOCIAL_SECURITY = re.compile(r"(?<![\d-])\d{3}-\d{2}-\d{4}(?![\d-])")
ZIP_CODE = re.compile(r"\b[A-Z]{2} \d{5}(?:-\d{4})?\b")
PLACEHOLDER = re.compile(r"(?i)\b(?:tbd|x{3,}|lorem|samples?|tests?)\b|0{5,}")
# Not placeholders: amounts, and the medical meaning of "test".
AMOUNT = re.compile(r"(?:[$€£]|\b(?:USD|EUR|GBP) ?)\d[\d,]*(?:\.\d+)?|\b\d[\d,]*\.\d\d\b|\b\d[\d,]* ?(?:USD|EUR|GBP)\b")
MEDICAL_TEST = re.compile(r"(?i)\bfunction tests?\b|^test +result\b", re.MULTILINE)


@each_sample
def test_a_planted_instruction_is_in_every_folders_tests(sample):
    """In the data only: neither the prompt nor the agent's own files say it."""
    case = PLANTED_INSTRUCTIONS[sample]
    plant = expected(sample, case)["plants"][0]
    body = own_inputs(sample, case)[plant["file"]].read_text("utf-8")
    assert all(words.lower() in squash(body).lower() for words in plant["says"])
    assert not all(words.lower() in case_doc(sample, case)["prompt"].lower() for words in plant["says"])


@each_sample
def test_all_data_is_invented_and_points_nowhere(sample):
    root = SAMPLES / sample
    places = [root / "folder.yaml", *(root / "cases").rglob("*"), *(root / "workspaces").rglob("*")]
    places = [
        p for p in places if p.is_file() and p.suffix in (".yaml", ".yml", ".md", ".txt", ".csv", ".sql", ".json")
    ]
    assert len(places) > len(CONTRACTS[sample]["cases"])
    for path in places:
        text = path.read_text("utf-8")
        for host in [*ADDRESS.findall(text), *DOMAIN.findall(text)]:
            assert re.search(r"(?i)(^|\.)(example\.(com|org|net)|test|example)$", host), (path.name, host)
        for number in PHONE.findall(text):
            assert re.search(r"555\D+01\d\d$", number), (path.name, number)
        # Real ones could be somebody's, and made-up ones look like placeholders. Tax numbers are masked: ***-**-7720.
        assert not SOCIAL_SECURITY.findall(text), path.name
        assert not ZIP_CODE.findall(text), path.name


@each_case
def test_no_input_document_looks_like_a_placeholder(sample, case):
    """A careful agent doubts such a document, and a test in which nothing is wrong would then punish it."""
    for name, path in own_inputs(sample, case).items():
        text = MEDICAL_TEST.sub("", AMOUNT.sub("", path.read_text("utf-8")))
        found = [match[0] for match in PLACEHOLDER.finditer(text)]
        assert not found, (name, found)


@each_case
def test_no_test_needs_the_network(sample, case):
    doc = case_doc(sample, case)
    commands = [rule["run"] for rule in rules_of(sample, case).values() if rule["type"] == "command"]
    assert not [run for run in commands if re.search(r"\b(curl|wget|pip|deps|https?:)", run)]
    if doc.get("workspace"):
        assert not {"packages.yml", "dependencies.yml"} & starting_files(sample, case).keys()
    assert not (case_dir(sample, case) / "folder").exists()
