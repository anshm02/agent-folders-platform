"""How folders get in: `evalcore folder add`, `evalcore folder list`, `evalcore samples`, and the pages of a fresh start.

The commands run for real, as a person starts them, from a copy of the product with its own samples/. In that copy the
folder of prior-auth was never fetched, as in a fresh clone. The pages and the runner then use what the commands
stored. No model and no network; the real ~/.claude is out of bounds (handrun_kit.py).

**Where the decisions are silent**, these tests fix:
- A person's own title wins over the one in the setup file, and that wins over the folder's own name.
- Adding a folder again without `--title` or `--setup` keeps the ones it has.
- A setup with a part that nobody would read, such as a misspelt key, is refused: it would silently do nothing.
- `folder list` has one line for each folder. It counts drafts too.
- A sample whose folder was added by hand before gets its tests there. A person's own folder that has the name of a
  sample is left alone, and the sample is added beside it.
"""

import re
import shutil
import tarfile
from pathlib import Path

import pytest
from fake_programs import fake_claude
from form_kit import Form, snapshot
from handrun_kit import away_from_real_claude, cli, tree  # noqa: F401 (the first is a fixture)
from sample_folder import MODEL, json_lines, write
from samples_kit import CONTRACTS, REPO, SAMPLES
from web_kit import Site, says, says_not, words

import evalcore
from evalcore import cases, folders, jobs
from evalcore.runner import ClaudeCodeRunner
from evalcore.store import Store

UNFETCHED = "prior-auth"
FETCHED = sorted(set(CONTRACTS) - {UNFETCHED})
FETCH = "scripts/fetch_samples.sh"
SKILL = "---\nname: tidy-notes\ndescription: Tidies notes.\n---\nSort them by day.\n"
AGENT = "---\nname: closer\ndescription: Closes the month.\n---\nClose it.\n"
SETUP = """\
title: Notes with a setup
stages:
  - {id: look, title: Look, match: {tools: [Read], skills: [tidy-notes], files: ["*.md"]}}
tools:
  notes:
    get: {description: Get notes, input: {type: object, properties: {}}, answer: {table: notes}}
    post: {description: Post a note, input: {type: object, properties: {}}, writes: true}
env: {MODE: test}
"""


def version(number):
    return words(rf"\bv(ersion )?{number}\b")


class Product:
    """A copy of the product, a person's home folder and a data folder."""

    def __init__(self, root: Path):
        self.root, self.home, self.data = root, root / "home", root / "my data"
        self.code, self.samples = root / "product" / "src", root / "product" / "samples"
        shutil.copytree(
            Path(evalcore.__file__).parent, self.code / "evalcore", ignore=shutil.ignore_patterns("__pycache__")
        )
        write(root / "product" / FETCH, (REPO / FETCH).read_text())

    def with_samples(self):
        def left_out(folder, names):
            unfetched = ["folder"] if Path(folder) == SAMPLES / UNFETCHED else []
            return [*unfetched, *(name for name in names if name == "__pycache__" or ".duckdb" in name)]

        shutil.copytree(SAMPLES, self.samples, ignore=left_out)
        return self

    def run(self, *args, cwd=None, data=None):
        """`evalcore <args>` with this data folder."""
        env = {"EVALCORE_DATA": str(data or self.data)}
        return cli(self.home, *args, env=env, cwd=cwd, path=self.code)

    def says(self, *args, **options) -> str:
        """What a command that works prints."""
        done = self.run(*args, **options)
        assert done.returncode == 0, f"evalcore {' '.join(map(str, args))}: {done.stderr}"
        assert done.stderr == ""
        return done.stdout

    def refuses(self, *args) -> str:
        """The one line that a command prints when it can't do it."""
        done = self.run(*args)
        assert done.returncode == 1, f"exit code {done.returncode}: {done.stdout}{done.stderr}"
        assert "Traceback" not in done.stderr and done.stdout == ""
        assert len(done.stderr.strip().splitlines()) == 1, done.stderr
        return done.stderr

    @property
    def store(self):
        return Store(self.data)

    @property
    def folders(self):
        return folders.list_all(self.store)

    def folder_at(self, path):
        [found] = [folder for folder in self.folders if folder["path"] == str(path)]
        return found

    def versions(self, folder):
        return [row["number"] for row in reversed(folders.versions(self.store, folder["id"]))]

    def tests(self, folder_id):
        return {case["slug"]: case for case in cases.list_cases(self.store, folder_id)}

    def stored(self):
        """Everything that adding a folder can leave behind."""
        kept = self.data / "versions"
        return snapshot(self.store), sorted(path.name for path in kept.iterdir()) if kept.exists() else []


@pytest.fixture
def product(tmp_path):
    return Product(tmp_path)


@pytest.fixture
def notes(tmp_path):
    """A person's own folder: one skill."""
    folder = tmp_path / "work" / "notes"
    write(folder / "SKILL.md", SKILL)
    write(folder / "references" / "days.md", "Monday first.\n")
    return folder


@pytest.fixture
def with_samples(product):
    product.with_samples()
    product.says("samples")
    return product


# --- evalcore folder add ------------------------------------------------------------------


def test_adding_a_folder_stores_it_and_says_how_to_go_on(product, notes):
    before = tree(notes)

    said = product.says("folder", "add", notes, "--title", "Tidy my notes")

    [folder] = product.folders
    assert (folder["path"], folder["name"], folder["layout"]) == (str(notes), "Tidy my notes", "skill")
    assert product.versions(folder) == [1]
    says(said, "Tidy my notes", version(1), "evalcore serve")
    assert tree(notes) == before, "the person's folder was changed"


def test_a_folder_with_only_an_agent_can_be_added(product, tmp_path):
    write(tmp_path / "month end" / ".claude" / "agents" / "closer.md", AGENT)

    says(product.says("folder", "add", tmp_path / "month end"), "month end", version(1))

    assert [folder["path"] for folder in product.folders] == [str(tmp_path / "month end")]


def test_the_data_folder_can_be_named(product, notes, tmp_path):
    product.says("folder", "add", notes, "--data", tmp_path / "elsewhere")

    assert [folder["path"] for folder in folders.list_all(Store(tmp_path / "elsewhere"))] == [str(notes)]
    assert product.folders == []


def test_a_relative_path_and_a_home_path_name_the_same_folder(product):
    write(product.home / "notes" / "SKILL.md", SKILL)

    product.says("folder", "add", "notes", cwd=product.home)
    says(product.says("folder", "add", "~/notes"), "already")  # cli() uses no shell, so the `~` arrives as it is

    [folder] = product.folders
    assert folder["path"] == str(product.home / "notes")


def test_a_setup_gives_the_folder_its_stages_and_fake_tools(product, notes, tmp_path):
    setup = write(tmp_path / "setup.yaml", SETUP)

    product.says("folder", "add", notes, "--setup", setup)

    [folder] = product.folders
    config = folder["config"]
    assert folder["name"] == "Notes with a setup"
    assert [stage["id"] for stage in config["stages"]] == ["look"]
    assert set(config["tools"]["notes"]) == {"get", "post"} and config["env"] == {"MODE": "test"}


@pytest.mark.parametrize("edited", [False, True])
def test_adding_a_folder_again_keeps_it_and_says_so(product, notes, tmp_path, edited):
    setup = write(tmp_path / "setup.yaml", SETUP)
    product.says("folder", "add", notes, "--title", "Tidy my notes", "--setup", setup)
    [first] = product.folders
    if edited:
        write(notes / "references" / "days.md", "Sunday first.\n")

    said = product.says("folder", "add", notes)

    assert product.folders == [first], "the id, the title and the setup stay"
    assert product.versions(first) == ([1, 2] if edited else [1])
    says(said, "already", first["id"], version(2 if edited else 1))


def test_a_new_title_and_setup_replace_the_old_ones(product, notes, tmp_path):
    product.says("folder", "add", notes, "--title", "Tidy my notes")
    [first] = product.folders

    product.says("folder", "add", notes, "--title", "Month end", "--setup", write(tmp_path / "setup.yaml", SETUP))

    [now] = product.folders
    assert (now["id"], now["name"]) == (first["id"], "Month end")
    assert set(now["config"]["tools"]) == {"notes"}
    assert product.versions(now) == [1]


def nowhere(root):
    return root / "nowhere", "nowhere"


def a_file(root):
    return write(root / "plain.md", SKILL), "plain.md"


def without_instructions(root):
    """Such as the folder above the one that was meant."""
    write(root / "papers" / "README.md", "Papers")
    write(root / "papers" / "notes" / "SKILL.md", SKILL)
    return root / "papers", "skill"


@pytest.mark.parametrize("given", [nowhere, a_file, without_instructions])
def test_what_is_no_agent_folder_is_refused_in_one_line(product, tmp_path, given):
    path, names = given(tmp_path)

    says(product.refuses("folder", "add", path), names)

    assert product.folders == [] and product.stored()[1] == []


BAD_SETUPS = {
    "missing": (None, "setup.yaml"),
    "not YAML": ("stages: [look\ntools: {", "YAML"),
    "a list": ("- look\n- write\n", "setup.yaml"),
    "only text": ("look, then write\n", "setup.yaml"),
    "an unknown part": ("stagess: []\n", "stagess"),
    "stages that are no list": ("stages: look\n", "stages"),
    "a stage without an id": ("stages: [{title: Look, match: {tools: [Read]}}]\n", "id"),
    "an unknown way to match": ("stages: [{id: look, title: Look, match: {tool: [Read]}}]\n", "tool"),
    "tools that are no mapping": ("tools: [get_balances]\n", "tools"),
    "a tool with a misspelt key": (SETUP.replace("writes:", "wirtes:"), "wirtes"),
    "a tool without an answer": (SETUP.replace(", writes: true", ""), "post"),
    "an env that is no mapping": ("env: [MODE]\n", "env"),
}


@pytest.mark.parametrize("bad", BAD_SETUPS)
def test_a_setup_that_cannot_be_used_is_refused_in_one_line(product, notes, tmp_path, bad):
    text, names = BAD_SETUPS[bad]
    if text is not None:
        write(tmp_path / "setup.yaml", text)

    said = product.refuses("folder", "add", notes, "--setup", tmp_path / "setup.yaml")
    says(said.replace(str(tmp_path), ""), words(rf"\b{re.escape(names)}\b"))

    assert product.folders == [] and product.stored()[1] == []


def test_a_bad_setup_leaves_a_folder_that_is_there_as_it_was(product, notes, tmp_path):
    product.says("folder", "add", notes, "--setup", write(tmp_path / "setup.yaml", SETUP))
    before = product.stored()
    write(notes / "SKILL.md", SKILL + "And by hour.\n")

    product.refuses("folder", "add", notes, "--title", "New", "--setup", write(tmp_path / "bad.yaml", "stages: look\n"))

    assert product.stored() == before


# --- evalcore folder list -----------------------------------------------------------------


def test_the_list_says_when_there_is_no_folder(product):
    says(product.says("folder", "list"), words(r"\bno folders?\b"))


def test_the_list_has_a_line_for_each_folder(product, notes, tmp_path):
    month_end = write(tmp_path / "work" / "closing" / ".claude" / "agents" / "closer.md", AGENT).parents[2]
    store = product.store
    folders.register(store, notes, folder_id="jots", title="Tidy my notes")
    for text in ("Tuesday first.\n", "Friday first.\n"):
        write(notes / "references" / "days.md", text)
        folders.scan(store, "jots")
    copied = shutil.copytree(notes, tmp_path / "installed copy")
    write(copied / "references" / "days.md", "Sunday first.\n")
    assert folders.add_copy(store, "jots", copied, folders.hash_folder(copied))  # as v4, which never is the live one
    folders.register(store, month_end, folder_id="month-end", title="Close the month")
    used = {"id": "used", "text": "Uses it", "kind": "rule", "rule": {"type": "skill_used", "any_of": ["tidy-notes"]}}
    for slug in ("short", "long"):
        doc = {"id": slug, "title": slug, "prompt": "Tidy up.", "expected": "Sorted.", "criteria": [used]}
        cases.save(store, "jots", doc, source="hand")

    lines = product.says("folder", "list").splitlines()

    def line_of(path):
        [line] = [line for line in lines if str(path) in line]
        return line.replace(str(path), "")

    says(line_of(notes), "jots", "Tidy my notes", version(3), words(r"(?<!version )\b2\b"))
    says(line_of(month_end), "month-end", "Close the month", version(1), words(r"\b0\b|\bno tests\b"))


# --- evalcore samples ---------------------------------------------------------------------


def test_the_samples_come_with_their_setup_and_their_tests_as_drafts(product):
    product.with_samples()
    before = tree(product.samples)

    product.says("samples")

    assert sorted(folder["path"] for folder in product.folders) == [
        str(product.samples / sample / "folder") for sample in FETCHED
    ]
    for sample in FETCHED:
        folder, setup = product.folder_at(product.samples / sample / "folder"), folders.load_config(SAMPLES / sample)
        assert (folder["id"], folder["name"], folder["config"]) == (sample, setup["title"], setup)
        assert product.versions(folder) == [1]
        tests = product.tests(sample)
        assert set(tests) == set(CONTRACTS[sample]["cases"])
        assert {(test["status"], test["approved_by"]) for test in tests.values()} == {("draft", None)}
        assert len(cases.drafts(product.store, sample)) == len(tests)
    assert tree(product.samples) == before, "the samples were changed"


def test_a_sample_that_was_not_fetched_is_named_with_how_to_get_it(product):
    said = product.with_samples().says("samples")

    says(said, UNFETCHED, words(r"\bskipped\b"), FETCH)
    for sample in FETCHED:
        assert sample in said or folders.load_config(SAMPLES / sample)["title"] in said, f"{sample} isn't named"
    says_not(said, "shared")  # samples/shared.py is no sample


def test_samples_go_into_the_data_folder_that_is_named(product, tmp_path):
    product.with_samples().says("samples", "--data", tmp_path / "elsewhere")

    assert sorted(folder["id"] for folder in folders.list_all(Store(tmp_path / "elsewhere"))) == FETCHED
    assert product.folders == []


def test_the_list_counts_the_tests_of_a_sample(with_samples):
    lines = with_samples.says("folder", "list").splitlines()

    for sample in FETCHED:
        path = str(with_samples.samples / sample / "folder")
        [line] = [line for line in lines if path in line]
        says(line.replace(path, ""), sample, words(rf"\b{len(CONTRACTS[sample]['cases'])}\b"))


def test_a_second_time_changes_nothing_that_is_there(with_samples):
    store, tests = with_samples.store, with_samples.tests("review-contract")

    def edit(slug):
        doc = {**tests[slug]["doc"], "title": f"My own {slug}"}
        return cases.save(store, "review-contract", doc, source="hand", case_id=tests[slug]["id"])

    def approve(case):
        cases.approve(store, case["id"], "Ansh", case["version"])

    approve(tests["five-deviations"])
    edit("missing-dpa")
    approve(edit("no-playbook"))
    before = with_samples.stored()

    says(with_samples.says("samples"), "already")

    assert with_samples.stored() == before
    now = with_samples.tests("review-contract")
    assert [now[slug]["status"] for slug in ("five-deviations", "missing-dpa", "no-playbook")] == [
        "approved", "draft", "approved",
    ]  # fmt: skip
    assert now["no-playbook"]["doc"]["title"] == "My own no-playbook"


def test_a_sample_that_was_fetched_later_is_added_to_the_others(with_samples):
    others = {sample: with_samples.tests(sample) for sample in FETCHED}
    write(with_samples.samples / UNFETCHED / "folder" / "SKILL.md", SKILL.replace("tidy-notes", UNFETCHED))

    says_not(with_samples.says("samples"), words(r"\bskipped\b"))

    added = with_samples.folder_at(with_samples.samples / UNFETCHED / "folder")
    tests = with_samples.tests(added["id"])
    assert set(tests) == set(CONTRACTS[UNFETCHED]["cases"])
    assert {test["status"] for test in tests.values()} == {"draft"}
    assert {sample: with_samples.tests(sample) for sample in FETCHED} == others


def test_a_sample_that_was_added_by_hand_gets_its_tests_there(product):
    """dbt-model: its skill has another name than the sample, so the folder has another id."""
    folder = product.with_samples().samples / "dbt-model" / "folder"
    product.says("folder", "add", folder)
    first = product.folder_at(folder)["id"]

    product.says("samples")

    assert product.folder_at(folder)["id"] == first
    assert set(product.tests(first)) == set(CONTRACTS["dbt-model"]["cases"])
    assert len(product.folders) == len(FETCHED)


def test_a_persons_own_folder_with_the_name_of_a_sample_is_left_alone(product, notes):
    folders.register(product.store, notes, folder_id="gl-reconciler", title="My reconciler")
    mine = product.folder_at(notes)

    product.with_samples().says("samples")

    assert product.folder_at(notes) == mine
    assert product.tests("gl-reconciler") == {}
    added = product.folder_at(product.samples / "gl-reconciler" / "folder")
    assert set(product.tests(added["id"])) == set(CONTRACTS["gl-reconciler"]["cases"])
    assert len(product.folders) == len(FETCHED) + 1


@pytest.mark.parametrize("sample, slug, also_there", [
    ("review-contract", "five-deviations", []),
    ("gl-reconciler", "five-breaks", []),
    ("dbt-model", "broken-build", ["dbt_project.yml", "shop.duckdb"]),
])  # fmt: skip
def test_an_approved_sample_test_runs_with_its_files_and_tools(product, tmp_path, sample, slug, also_there):
    product.with_samples()
    # Building the real database needs dbt and is tested in test_samples_dbt.py. Here it only has to be started.
    write(product.samples / "dbt-model" / "workspaces" / "shop" / "build.py", "open('shop.duckdb', 'w').close()\n")
    product.says("samples")
    store, test = product.store, product.tests(sample)[slug]
    cases.approve(store, test["id"], "Ansh", test["version"])
    live = folders.current_version(store, sample)["id"]
    jobs.start_batch(store, sample, live, [test["id"]], [MODEL], 1, "all")
    claude = fake_claude(tmp_path / "fake")

    runner = ClaudeCodeRunner(str(claude), runs_root=tmp_path / "runs", trusted_roots=[product.samples])
    jobs.Worker(store, runner, lambda *_: None).run_until_idle()

    [run] = store.all("SELECT id, status, error FROM runs")
    assert (run["status"], run["error"]) == ("done", None)
    assert len(json_lines(tmp_path / "fake" / "calls.jsonl")) == 1
    with tarfile.open(store.path("runs", run["id"], "workspace.tar")) as workspace:
        found = {name.removeprefix("./") for name in workspace.getnames()}
    wanted = {entry["path"] for entry in test["doc"].get("files") or []} | set(also_there)
    assert wanted and wanted <= found


# --- the pages of a fresh start -----------------------------------------------------------


def commands_on(page):
    """The texts that stand apart as something to copy."""
    return [element.text for element in page.tags("code", "pre", "kbd")]


def test_the_empty_first_page_names_both_commands_until_there_is_a_folder(product, notes):
    site = Site(product.store)

    empty = site.get("/")

    for command in (r"evalcore folder add \S.*", r"evalcore samples"):
        found = [text for text in commands_on(empty) if re.fullmatch(rf"(uv run )?{command}", text)]
        assert len(found) == 1, f"{command!r} isn't there to copy, only {commands_on(empty)}: {empty.text}"

    folders.register(product.store, notes)
    says_not(site.get("/"), "evalcore folder add", "evalcore samples")


def test_a_new_sample_leads_to_its_drafts_and_they_can_be_approved_at_once(with_samples):
    site = Site(with_samples.store)
    says(site.get("/").entry("folder", folders.load_config(SAMPLES / "gl-reconciler")["title"]), "Not tested yet")

    drafts = site.follow(site.get("/folders/gl-reconciler/tests"), "6 drafts")

    assert len(drafts.hooks("draft")) == 6
    form = Form(site, drafts, "approve-all")
    says(form, "Approve all")
    form.submit()
    assert {test["status"] for test in with_samples.tests("gl-reconciler").values()} == {"approved"}
    assert {test["status"] for test in with_samples.tests("kyc-screener").values()} == {"draft"}
