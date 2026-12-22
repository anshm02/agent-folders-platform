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
- A new setup is held against drafts and approved tests, not against retired ones.
"""

import json
import re
import shutil
import tarfile
from pathlib import Path

import pytest
import yaml
from fake_programs import fake_claude
from form_kit import Form, snapshot
from handrun_kit import away_from_real_claude, cli, hand, tree  # noqa: F401 (the first and `hand` are fixtures)
from sample_folder import MODEL, json_lines, write
from samples_kit import CONTRACTS, REPO, SAMPLES
from web_kit import Site, says, says_not, words

import evalcore
from evalcore import cases, claude_cli, cli as commands, folders, jobs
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


# --- what must not get in ------------------------------------------------------------------


@pytest.fixture
def typed(product, monkeypatch, capsys):
    """Like `product.run`, but in this process, for the many small refusals. HOME is the made-up one here too."""
    monkeypatch.setenv("EVALCORE_DATA", str(product.data))

    def run(*args):
        code = commands.main([str(arg) for arg in args])
        done = capsys.readouterr()
        return code, done.out, done.err

    return run


@pytest.fixture
def refused(typed, product):
    """Runs a command that must be refused in one line, with nothing changed. Returns the line, without `hide`."""

    def run(*args, hide=()):
        before = product.stored()
        code, out, err = typed(*args)
        assert code == 1, f"it was accepted: {out}"
        assert out == "" and len(err.strip().splitlines()) == 1, err
        assert product.stored() == before, "something was stored"
        for path in hide:
            err = err.replace(str(path), "")
        return err

    return run


def ignores_case(folder):
    """Most Macs do. `folder` must have a letter in its name."""
    return folder.with_name(folder.name.swapcase()).exists()


@pytest.fixture
def claude_folder(product):
    """A made-up ~/.claude, with a skill in every place, so that only the place can be the reason to refuse."""
    root = product.home / ".claude"
    write(root / ".credentials.json", "a secret login")
    for place in ("skills/my-skill", "projects/work", "plugins/marketplaces/team/plugins/closing/skills/close"):
        write(root / place / "SKILL.md", SKILL)
    return root


SETTINGS = {
    "itself": lambda root, tmp: root,
    "a folder in it": lambda root, tmp: root / "projects" / "work",
    "a way back out of a skill": lambda root, tmp: root / "skills" / "my-skill" / ".." / "..",
    "a link to it": lambda root, tmp: linked(tmp / "handy", root),
    "a link to a folder in it": lambda root, tmp: linked(tmp / "handy", root / "projects" / "work"),
    "a skill that is a link to another place in it": lambda root, tmp: linked(
        root / "skills" / "linked", root / "projects" / "work"
    ),
}


def linked(link, target):
    link.symlink_to(target)
    return link


@pytest.mark.parametrize("place", SETTINGS)
def test_claude_codes_own_folder_is_refused(refused, product, claude_folder, tmp_path, place):
    """It holds the login and every session. Each version would be a full copy."""
    path = SETTINGS[place](claude_folder, tmp_path)

    said = refused("folder", "add", path, hide=[path, claude_folder])

    says(said, "Claude")
    says_not(said, "No skill")
    assert product.stored()[1] == []


def test_claude_codes_own_folder_is_refused_in_any_letter_case(refused, claude_folder):
    if not ignores_case(claude_folder):
        pytest.skip("this disk tells letter cases apart")

    says(refused("folder", "add", claude_folder.with_name(".CLAUDE"), hide=[claude_folder.parent]), "Claude")


def test_a_folder_that_contains_claude_codes_folder_is_refused(refused, product, tmp_path):
    """Such as a folder of settings that ~/.claude links to. The home folder isn't in it."""
    dotfiles = tmp_path / "dotfiles"
    write(dotfiles / "skills" / "notes" / "SKILL.md", SKILL)
    write(dotfiles / "for claude" / ".credentials.json", "a secret login")
    linked(product.home / ".claude", dotfiles / "for claude")

    says(refused("folder", "add", dotfiles, hide=[dotfiles]), "Claude")

    assert product.stored()[1] == []


@pytest.mark.parametrize("place", ["skills/my-skill", "plugins/marketplaces/team/plugins/closing"])
@pytest.mark.parametrize("through_a_link", [False, True])
def test_a_skill_or_plugin_in_claude_codes_folder_can_be_added(
    typed, product, claude_folder, tmp_path, place, through_a_link
):
    path = linked(tmp_path / "handy", claude_folder / place) if through_a_link else claude_folder / place

    code, _, err = typed("folder", "add", path)

    assert (code, err) == (0, "")
    [folder] = product.folders
    assert product.versions(folder) == [1]


@pytest.mark.parametrize("whole", ["the home folder", "the folder above it"])
def test_the_whole_home_folder_is_refused(refused, product, whole):
    path = product.home if whole == "the home folder" else product.home.parent
    write(path / "skills" / "notes" / "SKILL.md", SKILL)

    says(refused("folder", "add", path), "home folder")


@pytest.mark.parametrize("there", [False, True], ids=["new data folder", "data folder that is there"])
def test_a_folder_with_the_data_in_it_is_refused_and_left_as_it_is(typed, notes, there):
    """Every version would hold all versions before it. The data folder isn't made first and then refused."""
    if there:
        Store(notes / "data")
    ignored = ["data"] if there else []  # opening a database changes its files
    before = tree(notes, ignored)

    code, _, err = typed("folder", "add", notes, "--data", notes / "data")

    assert code == 1 and len(err.strip().splitlines()) == 1
    says(err.replace(str(notes), ""), words(r"\bdata\b"))
    assert tree(notes, ignored) == before
    assert not (notes / "data" / "versions").exists()


def test_a_folder_typed_in_another_letter_case_is_the_same_one(typed, product, notes):
    if not ignores_case(notes):
        pytest.skip("this disk tells letter cases apart")
    assert typed("folder", "add", notes)[0] == 0
    before = product.stored()

    for spelling in (notes.with_name("NOTES"), notes.parent.with_name("Work") / "notes"):
        code, out, _ = typed("folder", "add", spelling)
        assert code == 0
        says(out, "already", version(1))
        assert product.stored() == before


# --- a folder that became private after it was added ----------------------------------------


class Became:
    """A folder that was added when nothing was wrong with it, and what is at its path by now."""

    def __init__(self, product, path, change, reason):
        self.product, self.path, self.reason = product, path, reason
        self.id = folders.register(product.store, path, title="Tidy my notes")["id"]
        change()
        write(Path(path) / "new.txt", "this would be a new version")
        self.before = self.kept()

    def kept(self):
        """Not the whole database: a sent form may be noted there."""
        tables, copies = self.product.stored()
        return tables["folders"], tables["folder_versions"], copies


def relinked(link, target):
    link.unlink()
    link.symlink_to(target)


def link_to_claude(product, notes, tmp):
    claude = product.home / ".claude"
    write(claude / "skills" / "my-skill" / "SKILL.md", SKILL)
    write(claude / ".credentials.json", "a secret login")
    link = linked(tmp / "handy", claude / "skills" / "my-skill")
    return link, lambda: relinked(link, claude), "files of Claude Code"


def dotfiles_in_use(product, notes, tmp):
    dotfiles = tmp / "dotfiles"
    write(dotfiles / "skills" / "notes" / "SKILL.md", SKILL)

    def change():
        write(dotfiles / ".credentials.json", "a secret login")
        linked(product.home / ".claude", dotfiles)

    return dotfiles, change, "files of Claude Code"


def link_to_home(product, notes, tmp):
    write(product.home / "skills" / "notes" / "SKILL.md", SKILL)
    link = linked(tmp / "handy", notes)
    return link, lambda: relinked(link, product.home), "home folder"


def link_to_the_data(product, notes, tmp):
    holding = tmp / "holding"
    write(holding / "skills" / "notes" / "SKILL.md", SKILL)
    product.data = holding / "data"
    link = linked(tmp / "handy", notes)
    return link, lambda: relinked(link, holding), "evalcore's own data"


@pytest.fixture(params=[link_to_claude, dotfiles_in_use, link_to_home, link_to_the_data], ids=lambda make: make.__name__)
def became(request, product, notes, tmp_path):
    return Became(product, *request.param(product, notes, tmp_path))


def test_looking_for_changes_says_why_such_a_folder_is_not_copied(became):
    site = Site(became.product.store)
    page = site.get(f"/folders/{became.id}")
    says_not(page, became.reason)

    after = Form(site, page, "look-for-changes").outcome()

    says(after, became.reason)
    says_not(after, "Nothing changed")
    assert became.kept() == became.before


def test_a_scan_refuses_such_a_folder_as_adding_it_does(became, typed):
    code, _, said = typed("folder", "add", became.path, "--data", became.product.data)
    assert code == 1
    says(said, became.reason)

    with pytest.raises(ValueError) as refusal:
        folders.scan(became.product.store, became.id)

    assert f"evalcore: {refusal.value}\n" == said
    assert became.kept() == became.before


@pytest.mark.parametrize("named", ["as it was added", "with its links resolved"])
def test_such_a_folder_is_no_copy_that_a_session_used(became, named):
    path = became.path if named == "as it was added" else became.path.resolve()

    assert folders.add_copy(became.product.store, became.id, path, folders.hash_folder(path)) is None

    assert became.kept() == became.before


def test_a_private_folder_is_no_copy_of_another_one(product, notes, claude_folder):
    """The folder itself is fine, but the session names a place that isn't."""
    folder = folders.register(product.store, notes)
    before = product.stored()

    assert folders.add_copy(product.store, folder["id"], claude_folder, folders.hash_folder(claude_folder)) is None

    assert product.stored() == before


def test_a_skill_and_an_installed_plugin_in_claude_codes_folder_still_get_new_versions(product, claude_folder):
    skill = claude_folder / "skills" / "my-skill"
    folder = folders.register(product.store, skill)
    write(skill / "SKILL.md", SKILL + "And by hour.\n")
    installed = claude_folder / "plugins" / "marketplaces" / "team" / "plugins" / "closing"

    assert folders.scan(product.store, folder["id"])["number"] == 2
    assert folders.add_copy(product.store, folder["id"], installed, folders.hash_folder(installed))
    assert product.versions(folder) == [1, 2, 3]


def test_a_session_with_such_a_folder_is_still_shown(hand):  # noqa: F811
    """Opening the page reads the inbox."""
    write(hand.skill_dir / "SKILL.md", hand.skill_dir.joinpath("SKILL.md").read_text() + "Edited since it was added.\n")
    hand.fire(hand.used().say("Done."))
    [used] = hand.meta(hand.inbox / hand.session().id)["folders"]
    assert used["certain"] and used["version_hash"] == folders.hash_folder(hand.folder), "the session names this content"
    (hand.home / ".claude").rename(hand.tmp / "claude before")
    linked(hand.home / ".claude", hand.folder)
    copies = sorted(path.name for path in (hand.data / "versions").iterdir())

    page = Site(hand.store).get("/folders/gl-reconciler/runs")

    says(page.hook("run"), "Reconcile November")
    [run] = hand.store.all("SELECT version_id FROM runs")
    assert run["version_id"] is None
    assert [row["number"] for row in folders.versions(hand.store, "gl-reconciler")] == [1]
    assert sorted(path.name for path in (hand.data / "versions").iterdir()) == copies
    assert not (hand.data / "inbox_damaged").exists()


# --- setups that must not get in ----------------------------------------------------------


def test_a_setup_that_is_no_text_is_refused(refused, notes, tmp_path):
    (tmp_path / "setup.yaml").write_bytes(b"\x89PNG\r\n\x1a\n\xff\xfe\x00")

    says(refused("folder", "add", notes, "--setup", tmp_path / "setup.yaml"), "It is not a text file.")


SET_BY_THE_RUN = sorted(claude_cli.child_env("tmp", "zdot", [], {}))
STEERING = [
    "CLAUDECODE", "CLAUDE_CONFIG_DIR", "ANTHROPIC_API_KEY", "ANTHROPIC_BASE_URL", "NODE_OPTIONS", "NODE_EXTRA_CA_CERTS",
    "DYLD_INSERT_LIBRARIES", "LD_PRELOAD", "BASH_ENV", "ENV", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY",
    "BUN_INSTALL", "BUN_OPTIONS", "GIT_SSH_COMMAND", "GIT_CONFIG_GLOBAL", "SSL_CERT_FILE", "RIPGREP_CONFIG_PATH",
]  # fmt: skip
NO_NAMES = ["", "MY-MODE", "1ST", "MY MODE", "MODE=1", "MÖDE", "MODE\n"]


def with_env(**env):
    return json.dumps({"env": env})  # JSON is YAML too


@pytest.mark.parametrize("name", [*SET_BY_THE_RUN, *STEERING])
@pytest.mark.parametrize("spelled", [str.upper, str.lower], ids=["upper", "lower"])
def test_a_variable_that_steers_the_run_is_refused(refused, notes, tmp_path, name, spelled):
    setup = write(tmp_path / "setup.yaml", with_env(MODE="test", **{spelled(name): "mine"}))

    said = refused("folder", "add", notes, "--setup", setup, hide=[tmp_path])

    assert re.search(rf"\b{re.escape(spelled(name))}\b", said), said


@pytest.mark.parametrize("name", NO_NAMES)
def test_a_name_that_no_variable_can_have_is_refused(refused, notes, tmp_path, name):
    setup = write(tmp_path / "setup.yaml", with_env(**{name: "mine"}))

    says(refused("folder", "add", notes, "--setup", setup, hide=[tmp_path]), "env", repr(name))


def test_a_variable_with_a_null_character_is_refused(refused, notes, tmp_path):
    setup = write(tmp_path / "setup.yaml", with_env(MODE="a\0b"))

    said = refused("folder", "add", notes, "--setup", setup, hide=[tmp_path])

    says(said, "MODE")
    assert "\0" not in said


def test_harmless_variables_are_kept(typed, product, notes, tmp_path):
    """Some only look like the refused ones."""
    env = {"DBT_PROFILES_DIR": ".", "_x1": "1", "HOMEPAGE": "a", "MY_PATH": "b", "ENVIRONMENT": "c", "LDAP_HOST": "d",
           "PROXY_NAME": "e", "NODES": "f", "mode": "g", "PYTHONPATH": "lib", "PYTHONUTF8": "1", "PYTHON_ENV": "h", "BUNDLE_PATH": "i",
           "GITHUB_ORG": "j", "SSLMODE": "k"}  # fmt: skip

    code, _, err = typed("folder", "add", notes, "--setup", write(tmp_path / "setup.yaml", with_env(**env)))

    assert (code, err) == (0, "")
    assert product.folders[0]["config"]["env"] == env


@pytest.mark.parametrize("name, value", [
    ("HOME", "/tmp"), ("node_options", "--require x.js"), ("CLAUDE_CONFIG_DIR", "/tmp"), ("MY-MODE", "a"), ("MODE", "a\0b"),
], ids=["HOME", "node_options", "CLAUDE_CONFIG_DIR", "MY-MODE", "null character"])  # fmt: skip
def test_a_stored_setup_with_such_a_variable_starts_no_claude(sample, name, value):
    """It was stored before this was checked."""
    config = {**sample.folder["config"]}
    config["env"] = {**config["env"], name: value}
    sample.store.execute("UPDATE folders SET config_json = ?", (json.dumps(config),))
    case_id = sample.add_case("november")
    jobs.start_batch(sample.store, "gl-reconciler", sample.version()["id"], [case_id], [MODEL], 1, "all")

    jobs.Worker(sample.store, ClaudeCodeRunner(runs_root=sample.runs_root), lambda *_: None).run_until_idle()

    runs = sample.store.all("SELECT status, error FROM runs")  # one that couldn't run may be tried again
    assert {run["status"] for run in runs} == {"infra_error"}
    assert all(name in run["error"] and "\0" not in run["error"] for run in runs), runs
    assert sample.calls() == []


BAD_TOOLS = {
    "two servers that differ in letter case": ({"notes": {}, "Notes": {}}, "Notes"),
    "a tool name with a space": ({"notes": {"get notes": {}}}, "get notes"),
    "a tool name with a dot": ({"notes": {"get.notes": {}}}, "get.notes"),
    "an empty tool name": ({"notes": {"": {}}}, "notes"),
    "a property that is no mapping": (
        {"notes": {"get": {"input": {"type": "object", "properties": {"day": "text"}}}}}, "day"),
    "an input that is a list": ({"notes": {"get": {"input": {"type": "array"}}}}, "object"),
    "an answer that is no number": ({"notes": {"get": {"answer": {"value": float("nan")}}}}, "notes.get"),
    "an endless answer": ({"notes": {"get": {"answer": {"value": float("inf")}}}}, "notes.get"),
    "an endless number inside an answer": (
        {"notes": {"get": {"answer": {"value": {"rows": [{"amount": float("-inf")}]}}}}}, "notes.get"),
}  # fmt: skip


@pytest.mark.parametrize("bad", BAD_TOOLS)
def test_fake_tools_that_would_break_a_run_are_refused(refused, notes, tmp_path, bad):
    """Only what `bad` names is wrong: the rest of each tool is filled in here."""
    servers, names = BAD_TOOLS[bad]
    fine = {"description": "Get notes", "input": {"type": "object", "properties": {}}, "answer": {"value": 1}}
    tools = {server: {name: {**fine, **tool} for name, tool in (given or {"get": {}}).items()}
             for server, given in servers.items()}  # fmt: skip
    setup = write(tmp_path / "setup.yaml", yaml.safe_dump({"tools": tools}))

    says(refused("folder", "add", notes, "--setup", setup, hide=[tmp_path]), names)


@pytest.fixture
def with_tests(typed, product, notes, tmp_path):
    """Tests of a folder with SETUP: a draft for its stage, an approved one for its tool, a retired one for both, and
    one that fits any setup."""
    assert typed("folder", "add", notes, "--setup", write(tmp_path / "setup.yaml", SETUP))[0] == 0
    [folder] = product.folders
    data = {"tools": {"notes": {"tables": {"notes": [{"day": "Monday"}]}}}}

    def add(slug, stage=None, **changes):
        used = {"id": "used", "text": "Uses it", "kind": "rule", "stage": stage,
                "rule": {"type": "skill_used", "any_of": ["tidy-notes"]}}  # fmt: skip
        doc = {"id": slug, "title": slug, "prompt": "Tidy up.", "expected": "Sorted.", "criteria": [used], **changes}
        return cases.save(product.store, folder["id"], doc, source="hand")

    add("fitting")
    add("staged", stage="look")
    tooled = add("tooled", **data)
    cases.approve(product.store, tooled["id"], "Ansh", tooled["version"])
    old = add("outworn", stage="look", **data)
    product.store.execute("UPDATE cases SET status = 'retired' WHERE id = ?", (old["id"],))
    return product


def test_a_new_setup_that_tests_do_not_fit_is_refused_and_names_them(refused, with_tests, notes, tmp_path):
    write(notes / "references" / "days.md", "Sunday first.\n")
    setup = write(tmp_path / "other.yaml", "stages: [{id: write, title: Write}]\n")

    said = refused("folder", "add", notes, "--title", "New", "--setup", setup, hide=[tmp_path])

    says(said, "staged", "tooled")
    says_not(said, "fitting", "outworn")


def test_a_new_setup_that_only_a_retired_test_does_not_fit_is_taken(typed, with_tests, notes, tmp_path):
    for slug in ("staged", "tooled"):
        with_tests.store.execute("UPDATE cases SET status = 'retired' WHERE slug = ?", (slug,))

    code, _, err = typed("folder", "add", notes, "--setup", write(tmp_path / "other.yaml", "env: {MODE: other}\n"))

    assert (code, err) == (0, "")
    assert with_tests.folders[0]["config"] == {"env": {"MODE": "other"}}


# --- what to do next ----------------------------------------------------------------------


def test_every_command_that_is_printed_can_be_pasted(product, notes, tmp_path):
    """`evalcore` alone isn't on the PATH."""
    product.with_samples()
    said = [product.says("folder", "list"), product.says("folder", "add", notes), product.says("samples"),
            product.says("folder", "add", notes, "--data", tmp_path / "other data")]  # fmt: skip

    for text in said:
        found = re.findall(r"(\S+ \S+ )?evalcore (?:folder|samples|serve)\b", " " + text)
        assert found and set(found) == {"uv run "}, text
    says(said[-1], f"uv run evalcore serve --data '{tmp_path / 'other data'}'")


# --- the pages of a fresh start -----------------------------------------------------------


def commands_on(page):
    """The texts that stand apart as something to copy."""
    return [element.text for element in page.tags("code", "pre", "kbd")]


def test_the_empty_first_page_names_both_commands_until_there_is_a_folder(product, notes):
    site = Site(product.store)

    empty = site.get("/")

    for command in (r"evalcore folder add \S.*", r"evalcore samples"):
        found = [text for text in commands_on(empty) if re.fullmatch(rf"uv run {command}", text)]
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
