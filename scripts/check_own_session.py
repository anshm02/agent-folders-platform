#!/usr/bin/env python3
"""One check with the real Claude: a session of one's own is logged, shown, graded and turned into a test in the UI.

  uv run python scripts/check_own_session.py OUT

Starts a normal `claude` session in a scratch folder with a contract and the review-contract skill, as a person would,
with the logging hook from `claude --settings FILE`. Your own settings are neither read nor changed. Then it opens the
session in the browser, has checks made for it, and turns it into a draft. Uses your subscription: one session, about
three questions for checks and drafts, and their grading. OUT gets the data, the pictures and session.jsonl.
"""
import argparse
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile

import yaml
from check_for_real import address_of
from playwright.sync_api import sync_playwright

from evalcore import folders
from evalcore.store import Store

ROOT = pathlib.Path(__file__).resolve().parents[1]
SAMPLE = ROOT / "samples" / "review-contract"
CASE = SAMPLE / "cases" / "five-deviations"
KEPT = ("HOME", "USER", "LOGNAME", "SHELL", "LANG", "PATH", "TMPDIR")  # so no key
WORK_MS = 600_000


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("out", type=pathlib.Path)
    out = parser.parse_args().out.resolve()
    out.mkdir(parents=True)
    env = {name: os.environ[name] for name in KEPT if name in os.environ}
    evalcore, data = pathlib.Path(sys.executable).with_name("evalcore"), out / "data"
    store, setup = Store(data), folders.load_config(SAMPLE)
    folders.register(store, SAMPLE / "folder", folder_id="review-contract", title=setup["title"], config=setup)
    settings = out / "handrun.json"
    subprocess.run([evalcore, "handrun", "settings", "--out", settings], check=True, env={**env, "EVALCORE_DATA": data})

    with tempfile.TemporaryDirectory(prefix="evalcore-own-session-") as scratch:
        work(pathlib.Path(scratch).resolve(), settings, out, env)

    with open(out / "serve.log", "wb") as log:
        server = subprocess.Popen([evalcore, "serve", "--no-open", "--port", "0", "--data", data], env=env,
                                  stdout=log, stderr=subprocess.STDOUT)
    try:
        with sync_playwright() as playwright:
            page = playwright.chromium.launch().new_page(viewport={"width": 1280, "height": 900})
            look(page, address_of(server, out / "serve.log"), out)
    finally:
        server.terminate()
        server.wait(60)


def work(folder, settings, out, env):
    case = yaml.safe_load((CASE / "case.yaml").read_text())
    shutil.copytree(SAMPLE / "folder", folder / ".claude" / "skills" / "review-contract")
    for file in case["files"]:
        target = folder / file["path"]
        target.parent.mkdir(parents=True, exist_ok=True)
        if "text" in file:
            target.write_text(file["text"])
        else:
            shutil.copy(CASE / file["from"], target)
    done = subprocess.run(
        ["claude", "-p", "--model", "claude-haiku-5-5", "--output-format", "stream-json", "--verbose",
         "--settings", settings, "--setting-sources", "project,local", "--strict-mcp-config",
         "--tools", "Skill,Read,Write,Glob,Grep", "--allowedTools", "Skill", "--permission-mode", "acceptEdits"],
        input="Use the review-contract skill. " + case["prompt"], cwd=folder, env=env, capture_output=True, text=True,
        timeout=900,
    )
    (out / "session.jsonl").write_text(done.stdout)
    if done.returncode:
        sys.exit(f"the session failed: {done.stderr[-1000:]}{done.stdout[-1000:]}")


def look(page, address, out):
    picture = lambda name: page.screenshot(path=out / f"{name}.png", full_page=True)
    part = lambda hook: page.locator(f'[data-test="{hook}"]')
    page.goto(address)
    page.get_by_role("link", name="1 new run of your own").click()
    part("run").first.get_by_role("link").first.click()
    picture("1_own_session")
    session = page.url
    part("make-checks").locator("button").click()
    done = page.locator('[data-test="job"][data-state="done"], [data-test="job"][data-state="failed"]')
    done.wait_for(timeout=WORK_MS)
    print("checks:", part("job").first.get_attribute("data-state"))
    print("verdicts:", part("criterion").count(), part("verdict").all_inner_texts())
    picture("2_graded")
    page.goto(session)
    part("turn-into-test").locator("button").click()
    page.wait_for_url("**/edit*")
    picture("3_draft")
    print("draft:", page.locator('[name="title"]').input_value())


if __name__ == "__main__":
    main()
