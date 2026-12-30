"""What a folder does, in plain words: its skills with their rules, its tools and its files, as the AI read them.

It also drafts a practice copy of every tool, so that nobody has to write one by hand. Quotes, names and practice copies
are checked in code: a rule whose words don't stand in the folder is dropped, and so is a tool that couldn't work.
"""

import json
from dataclasses import dataclass, field, replace
from pathlib import Path

from evalcore import adding, asking, background, folders, sentences
from evalcore.asking import is_filled, object_schema
from evalcore.drafting.answers import MODEL, DraftingError, fill, without_broken_characters
from evalcore.drafting.folder import INSTRUCTIONS, Folder, read_folder, show_files
from evalcore.grader.tags import block
from evalcore.store import Store, now

TASK = "Reading the folder"
EFFORT = "medium"
MOST_RULES, MOST_QUESTIONS = 12, 2  # of one skill, of a folder
EFFECTS = ("reads", "sends", "changes")
NOT_FOR_PEOPLE = (".py", ".sh", ".js", ".ts", ".json", ".yaml", ".yml", ".toml", ".lock", ".gitignore")
NOTHING_GIVEN = "None. Define those that the folder needs."
THESE_ARE_ALL = "The owner made these. They are all: add none."
MORE_ARE_FINE = "If the folder needs another one by now, add it with its full `definition`."
MOST_ROUNDS = 3  # of reading, if the folder is changed meanwhile

TEXT = {"type": "string"}
NAMED = {"title": TEXT, "about": TEXT}
RULE = object_schema(quote=TEXT, text=TEXT)
SECTION = object_schema(title=TEXT, rules={"type": "array", "items": RULE})
SCHEMA = object_schema(
    title=TEXT,
    summary=TEXT,
    skills={"type": "array", "items": object_schema(path=TEXT, **NAMED, sections={"type": "array", "items": SECTION})},
    tools={"type": "array", "items": object_schema(
        server=TEXT, name=TEXT, **NAMED, effect={"enum": list(EFFECTS)}, definition={"type": "object"},
    )},
    files={"type": "array", "items": object_schema(path=TEXT, **NAMED)},
    questions={"type": "array", "items": object_schema(question=TEXT, guess=TEXT)},
)  # fmt: skip


@dataclass(frozen=True)
class Guide:
    summary: str
    skills: list[dict]  # {path, name, title, about, sections: [{title, rules: [{text, quote}]}]}
    tools: list[dict]  # {server, name, title, about, effect}
    files: list[dict]  # {path, title, about}
    questions: list[dict]  # {question, guess, answer}
    drafted: list[str] = field(default_factory=list)  # the tools whose practice copies are ours: "server.name"
    version_id: int | None = None  # None: nobody has read the folder yet, so this is only what its files say

    @property
    def is_read(self) -> bool:
        return self.version_id is not None

    @property
    def open_questions(self) -> list[dict]:
        return [one for one in self.questions if one["answer"] is None]

    def skill(self, name: str) -> dict | None:
        """By its name, or by its file."""
        return next((skill for skill in self.skills if name in (skill["name"], skill["path"])), None)

    def tool(self, full_name: str) -> dict | None:
        """By the name that it has in a run, such as mcp__erp__get_order."""
        return next((one for one in self.tools if full_name == f"mcp__{one['server']}__{one['name']}"), None)


# --- reading a folder


def place(folder_id: str) -> str:
    return f"guide of {folder_id}"


def start(store: Store, folder_id: str) -> int:
    return background.start(store, place(folder_id), TASK, lambda: make(store, folder_id) and None)


def get(store: Store, folder_id: str) -> Guide:
    """The stored guide, or what can be said without the AI."""
    row = store.one("SELECT * FROM guides WHERE folder_id = ?", (folder_id,))
    if row is None:
        return _without_ai(store, folder_id)
    return Guide(**json.loads(row["guide_json"]), version_id=row["version_id"])


def is_current(store: Store, folder_id: str, guide: Guide) -> bool:
    """Whether it is about the folder as it is now."""
    return guide.version_id == folders.current_version(store, folder_id)["id"]


def make(store: Store, folder_id: str) -> Guide:
    """Ask the AI and store what it says. Raises DraftingError or RateLimited."""
    for _ in range(MOST_ROUNDS):
        guide = _make(store, folder_id)
        if guide and is_current(store, folder_id, guide):
            return guide
    raise DraftingError("The folder was changed again and again while it was read.")


def _make(store: Store, folder_id: str) -> Guide | None:
    """None if somebody else changed the tools meanwhile."""
    folder, before = read_folder(store, folder_id), get(store, folder_id)
    is_ours = bool(before.drafted) or not folder.catalogue  # what a person set up by hand stays as it is
    about = folders.describe(folder.root)
    answer = _ask(folder, is_ours)
    problems = _tool_problems(_new_tools(folder, answer)) if is_ours else []
    if problems:
        listed = "\n".join(f"- {problem}" for problem in problems)
        answer = _ask(folder, is_ours, f"An earlier answer could not be used, because of these practice tools:\n{listed}\n"
                              "Give the whole answer again, with this put right.")  # fmt: skip
    catalogue = _with_new(folder.catalogue, _new_tools(folder, answer)) if is_ours else folder.catalogue
    guide = _checked(folder, about, answer, catalogue, before)
    if is_ours:
        guide = replace(guide, drafted=[f"{server}.{name}" for server, tools in catalogue.items() for name in tools])
    with store.transaction():
        if (folders.get(store, folder_id)["config"].get("tools") or {}) != folder.catalogue:
            return None
        if catalogue != folder.catalogue:
            folders.change_config(store, folder_id, tools=catalogue)
        _save(store, folder_id, folder.version_id, guide)
        known = folders.get(store, folder_id)
        own_names = (about["name"], Path(known["path"]).name)
        if is_filled(answer["title"]) and known["name"] in own_names:  # a title that a person gave stays
            store.execute("UPDATE folders SET name = ? WHERE id = ?", (answer["title"].strip(), folder_id))
    return replace(guide, version_id=folder.version_id)


def make_if_old(store: Store, folder_id: str) -> Guide:
    found = get(store, folder_id)
    return found if is_current(store, folder_id, found) else make(store, folder_id)


def answer_question(store: Store, folder_id: str, question: str, answer: str) -> None:
    """What the person says about a tool. The guess counts if they agree with it."""
    with store.transaction():
        guide = get(store, folder_id)
        if question not in [one["question"] for one in guide.questions]:
            raise ValueError("This question is not asked any more. Open the folder again.")
        questions = [{**one, "answer": answer} if one["question"] == question else one for one in guide.questions]
        _save(store, folder_id, guide.version_id, replace(guide, questions=questions))


def _save(store: Store, folder_id: str, version_id: int, guide: Guide) -> None:
    parts = {name: getattr(guide, name) for name in ("summary", "skills", "tools", "files", "questions", "drafted")}
    store.execute(
        "INSERT OR REPLACE INTO guides (folder_id, version_id, guide_json, created_at) VALUES (?, ?, ?, ?)",
        (folder_id, version_id, json.dumps(parts, ensure_ascii=False), now()),
    )


def _ask(folder: Folder, is_ours: bool, again: str = "") -> dict:
    tools = NOTHING_GIVEN
    if folder.catalogue:
        given = block("input", json.dumps(folder.catalogue, ensure_ascii=False))
        tools = f"{given}\n\n{MORE_ARE_FINE if is_ours else THESE_ARE_ALL}"

    def problem_with(answer) -> str | None:
        if not isinstance(answer, dict) or set(answer) != set(SCHEMA["properties"]):
            return "a part is missing"
        return None if is_filled(answer["summary"]) else "it has no summary"

    answer, _ = asking.ask(
        who="Reading the folder", error=DraftingError, model=MODEL, effort=EFFORT, system=fill("guide_system"),
        prompt=fill("guide", files=show_files(folder.root), tools=tools, again=again), schema=SCHEMA,
        problem_with=problem_with,
    )  # fmt: skip
    return without_broken_characters(answer)


# --- checking what it says


def _checked(folder: Folder, about: dict, answer: dict, catalogue: dict, before: Guide) -> Guide:
    names = {one["path"]: one for kind in ("skills", "agents") for one in about[kind]}
    texts = {path: folders.read_file(folder.root, path).decode("utf-8", errors="replace") for path in names}
    told = {one["path"]: one for one in answer["skills"] if one["path"] in names}
    skills = [_skill(names[path], one, texts[path]) for path, one in told.items()]
    skills += [_skill_without_ai(one) for path, one in names.items() if path not in told]
    known = {(one["server"], one["name"]): one for one in answer["tools"]}
    others = set(folders.files(folder.root)) - set(names)
    answered = [one for one in before.questions if one["answer"] is not None]  # they stay
    asked = [{"question": one["question"].strip(), "guess": one["guess"].strip(), "answer": None}
             for one in answer["questions"] if one["question"].strip() and one["guess"].strip()
             and one["question"].strip() not in [known["question"] for known in answered]]  # fmt: skip
    return Guide(
        summary=answer["summary"].strip(),
        skills=skills,
        tools=[_tool(server, name, tool, known.get((server, name)))
               for server, tools in catalogue.items() for name, tool in tools.items()],
        files=[_named(one, path=one["path"]) for one in answer["files"] if one["path"] in others],
        questions=[*answered, *asked[: max(0, MOST_QUESTIONS - len(answered))]],
    )  # fmt: skip


def _named(one: dict, **parts) -> dict:
    return {**parts, "title": one["title"].strip(), "about": one["about"].strip().removesuffix(".")}


def _skill(known: dict, told: dict, text: str) -> dict:
    sections, left = [], MOST_RULES
    for section in told["sections"]:
        rules = [
            {"text": rule["text"].strip(), "quote": rule["quote"].strip()}
            for rule in section["rules"]
            if rule["text"].strip() and sentences.place(rule["quote"], text)
        ][:left]
        left -= len(rules)
        if rules:
            sections.append({"title": section["title"].strip(), "rules": rules})
    return _named(told, path=known["path"], name=known["name"], sections=sections)


def _tool(server: str, name: str, tool: dict, told: dict | None) -> dict:
    """What it does to the world is read from the practice copy: `writes` is what counts, not what the AI says."""
    if told is None:
        about = sentences.first_sentence(tool.get("description", ""), 90).removesuffix(".")
        told = {"title": sentences.readable(name), "about": about, "effect": "changes"}
    effect = (told["effect"] if told["effect"] != "reads" else "changes") if tool.get("writes") else "reads"
    return {**_named(told, server=server, name=name), "effect": effect}


def _tool_problems(tools: list[dict]) -> list[str]:
    problems = []
    for tool in tools:
        if problem := _problem_with(tool):
            problems.append(f"{tool['server']}.{tool['name']}: {problem}")
    return problems


def _problem_with(tool: dict) -> str | None:
    try:
        adding.check_tools({tool["server"]: {tool["name"]: tool["definition"]}})
    except ValueError as error:
        return " ".join(str(error).split())


def _new_tools(folder: Folder, answer: dict) -> list[dict]:
    return [tool for tool in answer["tools"] if tool["name"] not in folder.catalogue.get(tool["server"], {})]


def _with_new(catalogue: dict, tools: list[dict]) -> dict:
    """The practice tools with those of the new ones that can work. None is taken away, because tests may use it."""
    found = {server: dict(known) for server, known in catalogue.items()}
    for tool in tools:
        if not _problem_with(tool):
            found.setdefault(tool["server"], {})[tool["name"]] = tool["definition"]
    try:
        adding.check_tools(found)
    except ValueError:  # two servers whose names differ only in letter case
        return catalogue
    return found


# --- without the AI


def _without_ai(store: Store, folder_id: str) -> Guide:
    folder = folders.get(store, folder_id)
    root = store.path("versions", folders.current_version(store, folder_id)["hash"])
    about = folders.describe(root)
    skills = [_skill_without_ai(one) for kind in ("skills", "agents") for one in about[kind]]
    names = [
        name for name in folders.files(root)
        if not INSTRUCTIONS.fullmatch(name) and not folders.is_hidden(name)
        and not name.lower().endswith(NOT_FOR_PEOPLE) and "license" not in name.lower()
    ]  # fmt: skip
    summary = folder["description"] or next((skill["about"] for skill in skills if skill["about"]), "")
    return Guide(
        summary=sentences.first_sentence(summary),
        skills=skills,
        tools=[_tool(server, name, tool, None)
               for server, tools in (folder["config"].get("tools") or {}).items() for name, tool in tools.items()],
        files=[{"path": name, "title": sentences.readable(name.rpartition("/")[2].rpartition(".")[0]), "about": ""}
               for name in names],
        questions=[],
    )  # fmt: skip


def _skill_without_ai(known: dict) -> dict:
    return {
        "path": known["path"], "name": known["name"], "title": sentences.readable(known["name"]),
        "about": sentences.first_sentence(known["description"], 110).removesuffix("."), "sections": [],
    }  # fmt: skip
