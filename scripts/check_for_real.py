#!/usr/bin/env python3
"""One check with the real Claude, done in the browser: does Compare show exactly what a changed rubric breaks?

  uv run python scripts/check_for_real.py OUT [--tries 3]

Uses your subscription: 6 tests x 2 models x TRIES x 2 versions, and their grading. It copies the prior-auth folder to
OUT, approves its tests, runs them, makes the rubric strict, runs them again and opens Compare for each model.
OUT gets the data, the pictures and result.json. It must be outside git, because the folder is for local use only.
"""
import argparse
import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
import time

from playwright.sync_api import sync_playwright

from evalcore import cases, folders
from evalcore.store import Store

ROOT = pathlib.Path(__file__).resolve().parents[1]
SAMPLE = ROOT / "samples" / "prior-auth"
MODELS = {"claude-haiku-5-5": "Claude Haiku 5.5", "claude-sonnet-5-6": "Claude Sonnet 5.6"}


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("out", type=pathlib.Path)
    parser.add_argument("--tries", type=int, default=3)
    args = parser.parse_args()
    out = args.out.resolve()
    folder, data = out / "prior-auth" / "folder", out / "data"
    shutil.copytree(SAMPLE / "folder", folder)
    store, setup = Store(data), folders.load_config(SAMPLE)
    folders.register(store, folder, folder_id="prior-auth", title=setup["title"], config=setup)
    cases.import_dir(store, "prior-auth", SAMPLE / "cases", SAMPLE)

    server = subprocess.Popen(
        [pathlib.Path(sys.executable).with_name("evalcore"), "serve", "--no-open", "--port", "0", "--data", data],
        stdout=open(out / "serve.log", "wb"), stderr=subprocess.STDOUT,
        env={k: v for k, v in os.environ.items() if k not in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN")},
    )
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch()
            page = browser.new_page(viewport={"width": 1280, "height": 900})
            check(page, address_of(server, out / "serve.log"), out, folder, args.tries)
    finally:
        server.terminate()
        server.wait(60)


def address_of(server, log):
    for _ in range(200):
        if found := re.search(r"http://127\.0\.0\.1:\d+", log.read_text()):
            return found[0]
        if server.poll() is not None:
            break
        time.sleep(0.1)
    sys.exit(f"evalcore serve didn't start: {log.read_text()}")


def check(page, address, out, folder, tries):
    picture = lambda name: page.screenshot(path=out / f"{name}.png", full_page=True)
    tests = f"{address}/folders/prior-auth/tests"
    page.goto(f"{address}/folders/prior-auth/drafts")
    page.locator('[data-test="approve-all"] button').click()
    run_all(page, tests, tries)
    picture("1_results_of_v1")

    subprocess.run([sys.executable, SAMPLE / "make_strict.py", folder, out / "strict"], check=True)
    shutil.rmtree(folder)
    (out / "strict").rename(folder)
    page.goto(f"{address}/folders/prior-auth")
    page.locator('[data-test="look-for-changes"] button').click()
    run_all(page, tests, tries)
    picture("2_results_of_v2")

    result = {}
    for model, name in MODELS.items():
        page.goto(f"{address}/folders/prior-auth/history")
        page.get_by_role("link", name="Compare with v1").first.click()
        page.locator('select[name="model"]').select_option(model)
        page.get_by_role("button", name="Compare").click()
        picture(f"3_compare_{model}")
        result[name] = {
            group: page.locator(f'[data-test="{group}"] [data-test="test"]').all_inner_texts()
            for group in ("fixed", "broke", "still-fails", "still-passes", "not-comparable")
        }
    (out / "result.json").write_text(json.dumps(result, indent=1))
    print(json.dumps(result, indent=1))


def run_all(page, tests, tries):
    page.goto(tests)
    page.locator('[data-test="run-tests"]').first.click()
    form = page.locator('[data-test="run-form"]')
    for box in form.locator('[name="models"]').all():
        box.set_checked(box.get_attribute("value") in MODELS)
    form.locator('[name="tries"]').fill(str(tries))
    form.locator("button:not([data-test]):not([type=button])").click()
    page.locator('[data-test="progress"]').first.wait_for()
    started = time.monotonic()
    while page.locator('[data-test="progress"]').count():  # also through a usage limit
        time.sleep(20)
        page.goto(tests)
    print(f"{tries} tries on {len(MODELS)} models: {round(time.monotonic() - started)} s", flush=True)


if __name__ == "__main__":
    main()
