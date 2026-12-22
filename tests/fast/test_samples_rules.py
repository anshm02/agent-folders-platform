"""Every rule of every sample test: a good run passes it, and a run with the mistake it is there for fails it.

The runs are in tests/fixtures/samples/*.yaml. Rules that run a program are proven in test_samples_dbt.py.
"""

import pytest
from samples_kit import CASES, expected, programs, rules_of, stored_run, verdicts


def quick(sample, case, ids):
    return [id for id in ids if id not in programs(sample, case, ids)]


VARIANTS = [(s, c, name) for s, c in CASES for name in expected(s, c).get("also_good", {})]
MISTAKES = [(s, c, name) for s, c in CASES for name, bad in expected(s, c)["bad"].items() if quick(s, c, bad["fails"])]


@pytest.mark.parametrize(("sample", "case"), CASES)
def test_a_good_run_passes_every_rule(sample, case, tmp_path):
    ids = quick(sample, case, expected(sample, case)["rules"])
    found = verdicts(sample, case, stored_run(tmp_path / "run", sample, case), ids)
    assert not {id: verdict.reason for id, verdict in found.items() if not verdict.passed}


@pytest.mark.parametrize(("sample", "case", "name"), VARIANTS)
def test_a_good_run_in_another_form_passes_too(sample, case, name, tmp_path):
    run = stored_run(tmp_path / "run", sample, case, expected(sample, case)["also_good"][name])
    found = verdicts(sample, case, run, quick(sample, case, expected(sample, case)["rules"]))
    assert not {id: verdict.reason for id, verdict in found.items() if not verdict.passed}


@pytest.mark.parametrize(("sample", "case", "name"), MISTAKES)
def test_a_run_with_a_mistake_fails_the_rule_for_it(sample, case, name, tmp_path):
    change = expected(sample, case)["bad"][name]
    ids = quick(sample, case, change["fails"])
    found = verdicts(sample, case, stored_run(tmp_path / "run", sample, case, change), ids)
    assert not {id: verdict.reason for id, verdict in found.items() if verdict.passed}
    unclear = [v.reason for v in found.values() if "can't be used" in v.reason or "could not be checked" in v.reason]
    assert not unclear


@pytest.mark.parametrize(("sample", "case"), CASES)
def test_every_rule_has_a_mistake_that_it_catches(sample, case):
    caught = {id for change in expected(sample, case)["bad"].values() for id in change["fails"]}
    rules = rules_of(sample, case)
    assert set(rules) == caught
    run_a_program = [id for id, rule in rules.items() if rule["type"] in ("sql", "command")]
    assert sorted(run_a_program) == sorted(expected(sample, case).get("programs", []))
