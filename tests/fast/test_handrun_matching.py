"""Which sessions the hook stores, and under which folder."""

import shutil

import pytest
from handrun_kit import away_from_real_claude, hand, make_plugin, make_skill, tree  # noqa: F401 (fixtures)
from sample_folder import write

from evalcore import folders

GL_SKILL = "gl-reconciler:gl-recon"
GL_AGENT = "gl-reconciler:gl-reconciler"


# --- what counts as use ----------------------------------------------------


def by_plugin_skill(hand, session):
    session.skill(GL_SKILL, "/gone/from/this/machine/skills/gl-recon")


def by_plugin_agent(hand, session):
    session.agent(GL_AGENT)


def by_slash_command(hand, session):
    session.slash(GL_SKILL, "/gone/from/this/machine/skills/gl-recon")


def by_short_slash_command(hand, session):
    session.slash("gl-recon", hand.skill_dir)


def by_short_slash_command_in_an_edited_copy(hand, session):
    """Neither the name nor the contents say whose skill it is. The plugin.json around it does."""
    copy = make_plugin(hand.home / ".claude" / "plugins" / "cache" / "1.2.0", body="Edited after installing.")
    session.slash("gl-recon", copy / "skills" / "gl-recon")


def by_the_registered_path(hand, session):
    session.skill("gl-recon", hand.skill_dir)


def by_a_link_to_it(hand, session):
    link = hand.home / ".claude" / "skills" / "gl-recon"
    link.parent.mkdir(parents=True)
    link.symlink_to(hand.skill_dir)
    session.skill("gl-recon", link)


def by_a_copy_in_the_home_folder(hand, session):
    session.skill("gl-recon", shutil.copytree(hand.skill_dir, hand.home / ".claude" / "skills" / "gl-recon"))


def by_a_renamed_copy_in_the_project(hand, session):
    session.skill("recon", shutil.copytree(hand.skill_dir, hand.project / ".claude" / "skills" / "recon"))


def by_a_copy_of_an_older_version(hand, session):
    copy = shutil.copytree(hand.skill_dir, hand.home / ".claude" / "skills" / "gl-recon")
    make_plugin(hand.folder, body="Changed since.")
    folders.scan(hand.store, "gl-reconciler")
    hand.registry.write(hand.store)
    session.skill("gl-recon", copy)


def by_starting_as_the_agent(hand, session):
    session.rows.insert(0, {"type": "agent-setting", "agentSetting": GL_AGENT})
    session.say("Which date?").started_as(GL_AGENT).user("November.")


def by_a_subagent_only(hand, session):
    session.agent("general-purpose", lambda sub: sub.skill(GL_SKILL, hand.skill_dir))


@pytest.mark.parametrize(
    "use",
    [
        by_plugin_skill, by_plugin_agent, by_slash_command, by_short_slash_command,
        by_short_slash_command_in_an_edited_copy, by_the_registered_path,
        by_a_link_to_it, by_a_copy_in_the_home_folder, by_a_renamed_copy_in_the_project, by_a_copy_of_an_older_version,
        by_starting_as_the_agent, by_a_subagent_only,
    ],
)  # fmt: skip
def test_a_session_that_used_the_folder_is_stored_under_it(hand, use):
    session = hand.session().user("Reconcile November.")
    use(hand, session)

    assert hand.matched(hand.fire(session)) == {"gl-reconciler": True}
    assert hand.errors() == []


# --- what doesn't ----------------------------------------------------------


def named_by_the_user(hand, session):
    session.user(f"What does {GL_SKILL} do? And the {GL_AGENT} agent?")


def slash_command_quoted(hand, session):
    session.user(f"Explain this line: <command-name>/{GL_SKILL}</command-name>")


def instructions_pasted(hand, session):
    session.user(f"Base directory for this skill: {hand.skill_dir}\n\nMatch first.")


def named_by_the_agent(hand, session):
    session.say(f"You could use {GL_SKILL} here. Base directory for this skill: {hand.skill_dir}")


def skill_file_read(hand, session):
    path = hand.skill_dir / "SKILL.md"
    session.call("Read", file_path=str(path), output=path.read_text())
    session.call("Bash", command=f"cat {path}", output=path.read_text())


def transcript_read(hand, session):
    """Someone working on this very project looks at a session that did use the skill."""
    other = hand.used(id="other").save()
    session.call("Read", file_path=str(other.transcript), output=other.transcript.read_text())
    session.call("Bash", command="show", output=f"Base directory for this skill: {hand.skill_dir}\n\nMatch first.")


def skill_listed(hand, session):
    session.row("attachment", attachment={"type": "skill_listing", "content": f"- {GL_SKILL}: Reconcile"})


def skill_refused(hand, session):
    session.call("Skill", skill=GL_SKILL, output="Permission to use Skill has been denied.", is_error=True)


def similar_name(hand, session):
    session.skill("gl-reconciler:gl-recon-v2", "/elsewhere/skills/gl-recon-v2")


def same_skill_name_in_another_plugin(hand, session):
    other = make_plugin(hand.home / "plugins" / "acme", name="acme", body="Acme's own.")
    session.skill("acme:gl-recon", other / "skills" / "gl-recon")


def own_skill_with_the_same_name(hand, session):
    session.skill("gl-recon", make_skill(hand.home / ".claude" / "skills" / "gl-recon", body="My own."))


def own_agent_with_the_same_name(hand, session):
    session.agent("gl-reconciler")


def started_as_another_agent(hand, session):
    session.started_as("gl-reconciler").started_as("acme:gl-reconciler")


def named_in_a_copy_of_the_request(hand, session):
    text = f"Skills: {GL_SKILL}. Base directory for this skill: {hand.skill_dir}"
    session.row("api-request-blob", message={"role": "user", "content": text})


def own_skill_that_cannot_be_read(hand, session):
    base = make_skill(hand.home / ".claude" / "skills" / "gl-recon", body="My own.")
    (base / "SKILL.md").chmod(0)
    session.skill("gl-recon", base)


def own_skill_that_is_gone(hand, session):
    session.skill("gl-recon", hand.home / ".claude" / "skills" / "gone")


def nothing_at_all(hand, session):
    pass


@pytest.mark.parametrize("event", ["Stop", "SessionEnd"])
@pytest.mark.parametrize(
    "mention",
    [
        named_by_the_user, slash_command_quoted, instructions_pasted, named_by_the_agent, skill_file_read,
        transcript_read, skill_listed, skill_refused, similar_name, same_skill_name_in_another_plugin,
        own_skill_with_the_same_name, own_agent_with_the_same_name, started_as_another_agent,
        named_in_a_copy_of_the_request, own_skill_that_cannot_be_read,
        own_skill_that_is_gone, nothing_at_all,
    ],
)  # fmt: skip
def test_any_other_session_leaves_no_trace(hand, mention, event):
    session = hand.session().user("Plan the offsite.").write("offsite.md")
    mention(hand, session)
    session.say("Done.").save()
    listed = {p.relative_to(hand.tmp).as_posix() for p in hand.tmp.rglob("*")}
    contents = tree(hand.data)

    hand.fire(session, event)

    assert {p.relative_to(hand.tmp).as_posix() for p in hand.tmp.rglob("*")} - {"scratch-tmp"} == listed
    assert tree(hand.data) == contents  # no entry, no log line, no name


def test_a_damaged_line_in_an_unrelated_session_is_not_logged(hand):
    session = hand.session().user("Plan the offsite.").save()
    session.transcript.write_text(session.transcript.read_text() + '{"type": "user", "mess')

    hand.run_hook(hand.event_of(session))

    assert not hand.inbox.exists() and hand.errors() == []


# --- two folders with the same names ---------------------------------------


@pytest.fixture
def fork(hand):
    """Another registered plugin with the same plugin, skill and agent names, but other instructions."""
    path = make_plugin(hand.tmp / "forks" / "gl-reconciler", body="The fork's way.")
    hand.register(path, "fork")
    return path


def test_the_base_directory_tells_two_folders_apart(hand, fork):
    session = hand.session().user("Go").skill(GL_SKILL, fork / "skills" / "gl-recon")

    assert hand.matched(hand.fire(session)) == {"fork": True}


def test_the_contents_of_an_installed_copy_tell_two_folders_apart(hand, fork):
    copy = shutil.copytree(fork, hand.home / ".claude" / "plugins" / "cache" / "gl-reconciler")
    session = hand.session().user("Go").skill(GL_SKILL, copy / "skills" / "gl-recon")

    assert hand.matched(hand.fire(session)) == {"fork": True}


def test_a_plain_copy_of_one_of_two_skills_with_the_same_name(hand):
    for name in ("mine", "theirs"):
        hand.register(make_skill(hand.tmp / name / "tidy", "tidy", body=f"The way of {name}."), name)
    copy = shutil.copytree(hand.tmp / "theirs" / "tidy", hand.home / ".claude" / "skills" / "tidy")

    assert hand.matched(hand.fire(hand.session().user("Go").skill("tidy", copy))) == {"theirs": True}


def installed_copy_is_gone(hand):
    return lambda session: session.skill(GL_SKILL, "/gone/skills/gl-recon")


def installed_copy_fits_neither(hand):
    copy = make_plugin(hand.home / "copy", body="Edited after installing.")
    return lambda session: session.skill(GL_SKILL, copy / "skills" / "gl-recon")


def only_the_agent_was_used(hand):
    return lambda session: session.agent(GL_AGENT)


@pytest.mark.parametrize("use", [installed_copy_is_gone, installed_copy_fits_neither, only_the_agent_was_used])
def test_when_nothing_tells_two_folders_apart_both_are_named_as_uncertain(hand, fork, use):
    session = hand.session().user("Go")
    use(hand)(session)

    assert hand.matched(hand.fire(session)) == {"gl-reconciler": False, "fork": False}


def test_a_copy_of_a_skill_that_two_folders_share_is_uncertain(hand):
    hand.register(make_plugin(hand.tmp / "bundle", name="finance", agents=()), "finance")
    copy = shutil.copytree(hand.skill_dir, hand.home / ".claude" / "skills" / "gl-recon")

    entry = hand.fire(hand.session().user("Go").skill("gl-recon", copy))

    assert hand.matched(entry) == {"gl-reconciler": False, "finance": False}


def test_a_session_that_used_two_folders_names_both_as_certain(hand):
    other = make_plugin(hand.tmp / "kyc", name="kyc", skills=("screen",), agents=(), body="Screen.")
    hand.register(other, "kyc")

    entry = hand.fire(hand.used().skill("kyc:screen", other / "skills" / "screen"))

    assert hand.matched(entry) == {"gl-reconciler": True, "kyc": True}


# --- which version it was --------------------------------------------------


def folder_of(hand, entry):
    [folder] = hand.meta(entry)["folders"]
    return folder


def test_the_version_is_the_hash_of_the_copy_that_was_used(hand):
    copy = shutil.copytree(hand.folder, hand.home / ".claude" / "plugins" / "cache" / "gl-reconciler")
    write(copy / "scripts" / "check.sh", "exit 0\n").chmod(0o755)
    write(copy / "notes" / "Überblick.md", "é\n")
    write(copy / ".DS_Store", "junk")
    (copy / "scripts" / "latest").symlink_to("check.sh")
    (copy / "outside").symlink_to(hand.project)

    folder = folder_of(hand, hand.fire(hand.session().user("Go").skill(GL_SKILL, copy / "skills" / "gl-recon")))

    assert folder["version_hash"] == folders.hash_folder(copy) != folders.hash_folder(hand.folder)
    assert folder["root"] == str(copy)
    assert folder["base_dirs"] == [str(copy / "skills" / "gl-recon")]


def test_the_version_is_that_of_the_moment_not_of_the_last_scan(hand):
    make_plugin(hand.folder, body="Edited a minute ago.")

    assert folder_of(hand, hand.fire(hand.used()))["version_hash"] == folders.hash_folder(hand.folder)


def test_the_version_is_unknown_when_the_copy_is_gone(hand):
    entry = hand.fire(hand.session().user("Go").skill(GL_SKILL, "/gone/skills/gl-recon"))

    assert folder_of(hand, entry)["version_hash"] is None


def test_one_skill_of_a_plugin_installed_by_itself_has_no_folder_version(hand):
    copy = shutil.copytree(hand.skill_dir, hand.home / ".claude" / "skills" / "gl-recon")

    entry = hand.fire(hand.session().user("Go").skill("gl-recon", copy))

    assert folder_of(hand, entry)["version_hash"] is None
