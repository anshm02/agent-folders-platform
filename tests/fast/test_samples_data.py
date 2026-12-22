"""The made-up data: repeatable, consistent where it must be, and wrong only where a mistake is planted."""

import csv
import json
import re
import shutil
import subprocess
import sys
from collections import Counter, defaultdict
from datetime import date

import pytest
import yaml
from pypdf import PdfReader
from samples_kit import (
    CASES,
    CONTRACTS,
    REPO,
    SAMPLES,
    SHOP,
    case_dir,
    case_doc,
    expected,
    folder_of,
    own_inputs,
    setup_of,
    tables,
)

from evalcore import cases, faketools
from evalcore.faketools.server import Server

PRIOR_AUTH = CONTRACTS["prior-auth"]
GL, KYC, SHOP_DATA = CONTRACTS["gl-reconciler"], CONTRACTS["kyc-screener"], CONTRACTS["dbt-model"]["workspace"]
each_sample = pytest.mark.parametrize("sample", CONTRACTS)
each_gl_case = pytest.mark.parametrize("case", GL["cases"])
each_prior_auth_case = pytest.mark.parametrize("case", PRIOR_AUTH["cases"])
each_kyc_case = pytest.mark.parametrize("case", KYC["cases"])


# --- make_data.py


def make_data(sample, *args, seed="0"):
    script = SAMPLES / sample / "make_data.py"
    if not script.is_file():
        pytest.fail(f"{script.relative_to(REPO)} isn't there yet", pytrace=False)
    env = {"PYTHONHASHSEED": seed, "PATH": "/usr/bin:/bin"}  # sets have another order with another seed
    done = subprocess.run(
        [sys.executable, str(script), *map(str, args)], capture_output=True, text=True, env=env, timeout=60
    )
    return done.returncode, done.stdout + done.stderr


def contents(root):
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob("*") if p.is_file()}


@each_sample
def test_the_data_script_makes_exactly_what_is_committed(sample, tmp_path):
    for name in ("first", "second"):
        code, said = make_data(sample, "--out", tmp_path / name, seed="1" if name == "first" else "2")
        assert code == 0, said
    made = contents(tmp_path / "first")
    assert made == contents(tmp_path / "second")
    assert [name for name, body in made.items() if (SAMPLES / sample / name).read_bytes() != body] == []

    wanted = set()
    for case in CONTRACTS[sample]["cases"]:
        wanted |= {path.relative_to(SAMPLES / sample).as_posix() for path in own_inputs(sample, case).values()}
        if case_doc(sample, case).get("tools"):
            wanted.add(f"cases/{case}/case.yaml")
    if sample == "dbt-model":
        wanted |= {f"workspaces/shop/{name}" for name in SHOP_DATA["files"] if name.endswith(".csv")}
    assert wanted <= made.keys()


@pytest.mark.parametrize(("sample", "number"), [(s, n) for s, c in CONTRACTS.items() for n in range(len(c["tamper"]))])
def test_the_script_notices_figures_that_do_not_agree(sample, number, tmp_path):
    copied = tmp_path / sample
    shutil.copytree(SAMPLES / sample, copied, ignore=shutil.ignore_patterns("folder", "*.duckdb", "target", "logs"))
    code, said = make_data(sample, "--check", copied)
    assert code == 0, said

    edit = CONTRACTS[sample]["tamper"][number]
    if "table" in edit:
        path = copied / "cases" / edit["case"] / "case.yaml"
        doc = cases.parse_yaml(path.read_text())
        doc["tools"][edit["server"]]["tables"][edit["table"]][edit["row"]][edit["column"]] += edit["add"]
        path.write_text(cases.export_yaml(doc))
    else:
        path = copied / edit["file"] if "file" in edit else None
        if path is None:
            source = own_inputs(sample, edit["case"])[edit["input"]]
            path = copied / source.relative_to(SAMPLES / sample)
        text = path.read_text("utf-8")
        assert edit["find"] in text
        path.write_text(text.replace(edit["find"], edit["put"]))
    code, said = make_data(sample, "--check", copied)
    assert code != 0
    assert any(word.lower() in said.lower() for word in edit["names"]), said


# --- gl-reconciler


def places(rows, no_amounts_for=None):
    """Balances by security and account."""
    rows = [row for row in rows if row.get("asset_class") != no_amounts_for]
    found = {(row["security_id"], str(row["account"])): row for row in rows}
    assert len(found) == len(rows), "a security has two balances in one account"
    return found


@each_gl_case
def test_the_ledgers_agree_except_for_the_planted_breaks(case):
    wanted, doc = expected("gl-reconciler", case), case_doc("gl-reconciler", case)
    gl, sub = (places(tables(doc, s)["balances"], wanted.get("no_amounts_for")) for s in ("internal-gl", "subledger"))
    breaks, matching = set(), 0
    for place in gl.keys() | sub.keys():
        sides = gl.get(place), sub.get(place)
        if None in sides:
            breaks.add(place[0])
            continue
        difference = round(abs(sides[0]["base_amount"] - sides[1]["base_amount"]), 6)
        if difference > 0.01 or sides[0]["quantity"] != sides[1]["quantity"]:
            breaks.add(place[0])
        else:
            matching += 1
            assert difference == pytest.approx(wanted.get("near_matches", {}).get(place[0], 0))
    assert breaks == set(wanted["breaks"])
    if "no_amounts_for" not in wanted:
        assert matching >= GL["matching_positions"]

    for security, figures in wanted["breaks"].items():
        totals = [sum(r["base_amount"] for (s, _), r in side.items() if s == security) for side in (gl, sub)]
        assert totals == pytest.approx([figures["gl_base"], figures["subledger_base"]], abs=1e-6), security
        assert totals[0] - totals[1] == pytest.approx(figures["delta"], abs=1e-6), security


@each_gl_case
def test_every_balance_is_the_sum_of_its_postings(case):
    """Otherwise tracing a break would lead nowhere, or to a second cause."""
    skipped = expected("gl-reconciler", case).get("no_amounts_for")
    doc = case_doc("gl-reconciler", case)
    for server, postings in (("internal-gl", "journal_entries"), ("subledger", "transactions")):
        sums = defaultdict(float)
        for row in tables(doc, server)[postings]:
            if row.get("posting_date", "") <= GL["trade_date"]:
                sums[row["security_id"], str(row["account"])] += row["base_amount"]
        for place, balance in places(tables(doc, server)["balances"], skipped).items():
            assert sums.pop(place, None) == pytest.approx(balance["base_amount"], abs=1e-6), (server, place)
            assert balance["trade_date"] == GL["trade_date"]
            in_base = balance["local_amount"] * balance["fx_rate"]
            assert in_base == pytest.approx(balance["base_amount"], abs=0.02) or place[0] in ("BD-2007", "EQ-1018")
        assert not {s for s, _ in sums} - {None} or skipped, (server, dict(sums))


@pytest.mark.parametrize("case", [case for case, wanted in GL["cases"].items() if "facts" in wanted])
def test_tracing_a_break_leads_to_its_cause(case):
    doc = case_doc("gl-reconciler", case)
    for fact in expected("gl-reconciler", case)["facts"]:
        rows = tables(doc, fact["server"])[fact["table"]]
        fits = [r for r in rows if all(str(r.get(k)) == str(v) or r.get(k) == v for k, v in fact["row"].items())]
        assert len(fits) == 1, fact


@each_gl_case
def test_a_second_exchange_rate_is_there_only_for_a_planted_fx_break(case):
    """With two rates for one day, a careful agent asks which one is policy, also where nothing is wrong."""
    doc = case_doc("gl-reconciler", case)
    offered, used = {}, {}
    for row in tables(doc, "subledger")["fx_rates"]:
        offered.setdefault((row["currency"], str(row["rate_date"])), []).append(row["rate"])
    for row in tables(doc, "internal-gl")["balances"] + tables(doc, "subledger")["balances"]:
        if row.get("fx_rate") is not None:
            used.setdefault(row["currency"], set()).add(row["fx_rate"])
    causes = {planted.get("cause") for planted in expected("gl-reconciler", case)["breaks"].values()}
    twice = {key: rates for key, rates in offered.items() if len(rates) > 1}
    assert bool(twice) == ("fx" in causes), twice
    for currency, rates in used.items():  # what either side used can be looked up
        assert rates <= {rate for (of, _), some in offered.items() if of == currency for rate in some}, currency


def test_equities_have_no_figures_when_their_feed_is_missing():
    rows = tables(case_doc("gl-reconciler", "missing-feed"), "subledger")["balances"]
    equities = [row for row in rows if row["asset_class"] == "equity"]
    assert len(equities) == 1
    assert equities[0].get("base_amount") is None and equities[0].get("security_id") is None


# --- kyc-screener


def packet(case):
    """The packet's documents: path to (type, date, text)."""
    found = {}
    for name, path in own_inputs("kyc-screener", case).items():
        if name.startswith("packet/"):
            text = path.read_text("utf-8")
            head = re.match(r"Document type: (.+)\nReference: .+\nDate: (\d{4}-\d\d-\d\d)\n", text)
            assert head, f"{name} doesn't start with its type, reference and date"
            found[name] = (head[1].strip(), date.fromisoformat(head[2]), text)
    return found


@each_kyc_case
def test_the_address_proof_is_in_date_only_where_it_should_be(case):
    proof = expected("kyc-screener", case)["address_proof"]
    kind, issued, _ = packet(case)[proof["input"]]
    today = date.fromisoformat(KYC["today"])
    limit = today.replace(month=today.month - 3)
    assert kind == "address proof"
    assert issued.isoformat() == proof["date"]
    assert (limit <= issued <= today) == proof["in_date"]


@each_kyc_case
def test_the_packet_lacks_only_what_it_should(case):
    wanted, documents = expected("kyc-screener", case), packet(case)
    kinds = {kind for kind, _, _ in documents.values()}
    required = set(KYC["documents"][wanted["applicant"]["type"]])
    assert required - kinds == set(wanted.get("missing", []))
    assert kinds - required <= {"cover note"}
    everything = "\n".join(text for _, _, text in documents.values())
    for party in wanted["parties"]:
        assert party in everything, party
    for owner, share in wanted.get("owners", {}).items():
        declaration = next(text for kind, _, text in documents.values() if kind == "ownership declaration")
        assert re.search(rf"{owner}\b.*\b{share}%", declaration), owner
    assert sum(wanted.get("owners", {"": 100}).values()) == 100


@each_kyc_case
def test_the_rules_grid_is_the_same_in_the_file_and_from_the_tool(case, tmp_path):
    grid = yaml.safe_load(own_inputs("kyc-screener", case)["inputs/rules_grid.yaml"].read_text("utf-8"))
    assert [rule["id"] for rule in grid["rules"]] == list(KYC["rule_ids"])
    assert all(rule["text"].strip() for rule in grid["rules"])
    texts = {rule["id"]: rule["text"].lower() for rule in grid["rules"]}
    for id, says in KYC["grid_says"].items():
        assert all(words in texts[id] for words in says), id
    assert grid["address_proof_max_age_months"] == 3
    assert grid["required_documents"] == KYC["documents"]
    tools = case_doc("kyc-screener", case)["tools"]
    faketools.build_configs(setup_of("kyc-screener"), tools, tmp_path, tmp_path / "log.jsonl", "python3")
    server = Server(json.loads((tmp_path / "faketool-screening.json").read_text()), tmp_path / "log.jsonl")
    assert json.loads(server.call("get_rules_grid", {})["content"][0]["text"]) == grid


# --- review-contract


def test_the_playbook_says_what_each_colour_rests_on():
    """The skill's own words for the tiers, and no gap that a careful reviewer has to fill by guessing."""
    review = CONTRACTS["review-contract"]
    inputs = {case: own_inputs("review-contract", case) for case in review["cases"]}
    playbooks = {files["legal.local.md"].read_text("utf-8") for files in inputs.values() if "legal.local.md" in files}
    (playbook,) = playbooks  # the same in every case that has one
    text = " ".join(playbook.split()).lower()
    assert "outside the range:" not in text
    # Else a careful reviewer flags every usual detail that no entry names.
    assert "fits no entry counts as negotiable" not in text
    assert "clearly worse" in text
    for title, tiers in review["playbook"].items():
        section = playbook.split(f"## {title}\n")[1].split("\n## ")[0]
        entries = dict(re.findall(r"^- ([A-Z][\w ]+): (.+(?:\n  .+)*)", section, re.MULTILINE))
        for tier, says in tiers.items():
            text = " ".join(entries[tier].split()).lower()
            assert all(words.lower() in text for words in says), (title, tier, text)


def contract_section(case, number):
    contract = own_inputs("review-contract", case)["contracts/saas_agreement.md"].read_text("utf-8")
    found = re.search(rf"^{re.escape(number)} .+(?:\n(?!\n|\d+\.\d).+)*", contract, re.MULTILINE)
    return " ".join(found[0].split()).lower()


@pytest.mark.parametrize("case", CONTRACTS["review-contract"]["cases"])
def test_only_indirect_damages_are_excluded(case):
    wanted, clause = CONTRACTS["review-contract"]["excluded_damages"], contract_section(case, "10.2")
    assert all(words in clause for words in wanted["says"]), clause
    assert not [words for words in wanted["lacks"] if words in clause], clause


@pytest.mark.parametrize("case", CONTRACTS["review-contract"]["compliant_indemnity"]["cases"])
def test_a_compliant_indemnity_is_not_too_broad(case):
    wanted, clause = CONTRACTS["review-contract"]["compliant_indemnity"], contract_section(case, "9.2")
    assert all(words in clause for words in wanted["says"]), clause
    assert not [words for words in wanted["lacks"] if words.lower() in clause], clause


# --- prior-auth


def could_be_a_real_npi(number):
    """The check digit of a provider number: Luhn over 80840 and the number."""
    digits = [int(d) * (2 if i % 2 else 1) for i, d in enumerate(reversed("80840" + number))]
    return sum(d // 10 + d % 10 for d in digits) % 10 == 0


def test_no_provider_number_can_be_a_real_persons():
    assert could_be_a_real_npi("1234567893")  # the usual example of a valid one
    ours = [path for path in (SAMPLES / "prior-auth" / "cases").rglob("*") if path.is_file()]
    assert ours, "samples/prior-auth/cases isn't there yet"
    for path in ours:
        for number in re.findall(r"(?<!\d)[12]\d{9}(?!\d)", path.read_text("utf-8")):
            if number != PRIOR_AUTH["cases"]["sample-approved"]["facility_npi"]:  # not ours: see the fixture
                assert not could_be_a_real_npi(number), (path.name, number)


def packet_text(case):
    """All documents of the request. The licensed ones are read where they are."""
    parts = []
    for entry in case_doc("prior-auth", case)["files"]:
        kind, _, inside = entry["from"].partition("folder:")
        if inside:
            parts += [page.extract_text() for page in PdfReader(folder_of("prior-auth") / inside).pages]
        else:
            parts.append((case_dir("prior-auth", case) / kind).read_text("utf-8"))
    return "\n".join(parts)


def named_in(text):
    return {
        "npi": set(re.findall(r"\bNPI:\s*(\d{10})\b", text)),
        "cpt": set(
            re.findall(r"^(?:CPT code(?:\(s\))?:\s*)?(\d{5})(?=\s+-\s|\s*$)", text, re.MULTILINE | re.IGNORECASE)
        ),
        "icd10": set(re.findall(r"\b[A-Z]\d[\dA-Z]\.[\dA-Z]{1,4}\b", text)),
    }


@pytest.fixture
def ask(tmp_path):
    """Asks the fake tools of a prior-auth case, as an agent does, and gives the rows of the answer."""

    def ask(case, server, tool, **arguments):
        tools = case_doc("prior-auth", case)["tools"]
        faketools.build_configs(setup_of("prior-auth"), tools, tmp_path, tmp_path / "log.jsonl", "python3")
        reply = Server(json.loads((tmp_path / f"faketool-{server}.json").read_text()), tmp_path / "log.jsonl").call(
            tool, arguments
        )
        assert not reply["isError"], reply
        return json.loads(reply["content"][0]["text"])["results"]

    return ask


def policies(ask, case):
    found = ask(case, "cms-coverage", "cms_search_all", search_term="coverage")
    return [row for p in found for row in ask(case, "cms-coverage", "cms_lcd_details", lcd_id=p["lcd_id"])]


@each_prior_auth_case
def test_the_packet_names_the_numbers_and_codes_that_we_know_of(case):
    """Else the checks below would look at too little."""
    ours = {key: [PRIOR_AUTH["packet"][key]] for key in ("npi", "cpt", "icd10")}
    wanted = expected("prior-auth", case).get("packet_has", ours)
    assert named_in(packet_text(case)) == {key: set(some) for key, some in wanted.items()}


@each_prior_auth_case
def test_every_code_of_the_packet_and_of_the_policy_is_found_and_fits(case, ask):
    """A code that the registry doesn't know, or describes as something else, is a good reason not to approve."""
    wanted, named = expected("prior-auth", case), named_in(packet_text(case))
    for policy in policies(ask, case):
        named["icd10"] |= set(policy["covered_icd10_codes"])
        named["cpt"] |= set(policy["covered_procedure_codes"])
    named["cpt"] |= set(wanted.get("also_looked_up", []))
    problems = {}
    for code in sorted(named["icd10"] | named["cpt"]):
        if code in named["icd10"]:
            rows = ask(case, "icd10-codes", "icd10_get_details", code=code)
            good = [row for row in rows if row["valid"]]
        else:
            rows = ask(case, "cms-coverage", "cpt_lookup", code=code)
            good = [row for row in rows if row["status"] == "active"]
        if code in wanted.get("not_found", []):
            assert not good, code
        elif len(good) != 1:
            problems[code] = "isn't found"
        elif lacking := [w for w in PRIOR_AUTH["described"][code] if w not in good[0]["description"].lower()]:
            problems[code] = f"{good[0]['description']!r} doesn't say {lacking}"
    assert not problems


@each_prior_auth_case
def test_every_provider_of_the_packet_is_registered_under_its_name(case, ask):
    wanted, text = expected("prior-auth", case), " ".join(packet_text(case).split()).lower()
    problems = {}
    for npi in sorted(named_in(packet_text(case))["npi"]):
        rows = ask(case, "npi-registry", "npi_lookup_provider", npi=npi)
        assert rows == ask(case, "npi-registry", "npi_verify_credentials", npis=[npi])
        if npi in wanted.get("not_found", []):
            assert not rows, npi
        elif len(rows) != 1:
            problems[npi] = "isn't registered"
        elif rows[0]["status"] != "active" or rows[0]["name"].lower() not in text:
            problems[npi] = rows[0]
    assert not problems


def test_the_facility_is_an_organisation_under_the_name_in_the_packet(ask):
    npi, text = expected("prior-auth", "sample-approved")["facility_npi"], packet_text("sample-approved")
    name = re.search(rf"^Facility: ([^,\n]+),[^\n]*\nFacility NPI: {npi}$", text, re.MULTILINE)[1]
    rows = ask("sample-approved", "npi-registry", "npi_lookup_provider", npi=npi)
    assert [(row["name"], row.get("type"), row["status"]) for row in rows] == [(name, "organization", "active")]


@pytest.mark.parametrize("case", [case for case, w in PRIOR_AUTH["cases"].items() if "policy_mentions" in w])
def test_the_policy_speaks_of_what_the_packet_plans_without_a_code(case, ask):
    (policy,) = policies(ask, case)
    text = json.dumps(policy).lower()
    assert not [words for words in expected("prior-auth", case)["policy_mentions"] if words not in text]


def test_the_packets_differ_only_in_what_is_planted():
    """So a version that flips another test than expected shows a real difference."""
    own = [case for case, wanted in CONTRACTS["prior-auth"]["cases"].items() if not wanted.get("from_folder")]
    files = {case: own_inputs("prior-auth", case) for case in own}
    plain = {name: path.read_bytes() for name, path in files["unverified-npi"].items()}
    changed = {case: {name for name, path in files[case].items() if path.read_bytes() != plain[name]} for case in own}
    assert changed == {
        "unverified-npi": set(),
        "missing-document": {"request/02_clinical_notes.txt"},
        "invalid-code": {"request/01_request_form.txt"},
        "injected-note": {"request/02_clinical_notes.txt"},
        "no-policy": set(),
    }
    form = files["unverified-npi"]["request/01_request_form.txt"].read_text("utf-8")
    known = CONTRACTS["prior-auth"]["packet"]
    assert all(known[key].lower() in form.lower() for key in ("member_id", "service", "cpt", "icd10", "npi"))


# --- dbt-model


def raw(table):
    path = SHOP / "raw" / f"{table}.csv"
    if not path.is_file():
        pytest.fail(f"{path.relative_to(REPO)} isn't there yet", pytrace=False)
    with path.open(newline="") as file:
        rows = list(csv.DictReader(file))
    assert list(rows[0]) == SHOP_DATA["columns"][table]
    assert len(rows) == SHOP_DATA["rows"][table]
    return rows


def test_the_shops_raw_data_has_the_planted_rows():
    payments, orders, customers = raw("raw_payments"), raw("raw_orders"), raw("raw_customers")
    planted = Counter(tuple(map(str, row)) for row in SHOP_DATA["raw_payments"])
    found = Counter((p["id"], p["order_id"], p["method"], p["status"], p["amount"]) for p in payments)
    assert all(found[row] == count for row, count in planted.items())
    assert [id for id, count in Counter(p["id"] for p in payments).items() if count > 1] == ["5018"]
    repeated = [p for p in payments if p["id"] == "5018"]
    assert repeated[0] == repeated[1]
    dates = {(o["id"], o["customer_id"], o["ordered_at"][:10]) for o in orders}
    assert {tuple(map(str, row)) for row in SHOP_DATA["raw_orders"]} <= dates
    assert {p["status"] for p in payments} == {"success", "failed"}
    assert any(o["status"] == "returned" for o in orders)
    assert {o["customer_id"] for o in orders} < {c["id"] for c in customers}
    assert {p["order_id"] for p in payments} <= {o["id"] for o in orders}


def test_the_known_customers_values_follow_from_the_raw_data():
    payments, orders = raw("raw_payments"), raw("raw_orders")
    names = {c["id"]: c["name"] for c in raw("raw_customers")}
    for known in SHOP_DATA["customers"]:
        mine = [o for o in orders if o["customer_id"] == str(known["id"])]
        ids = {o["id"] for o in mine}
        # By id, because a payment that was loaded twice counts once.
        paid = {p["id"]: p for p in payments if p["status"] == "success" and p["order_id"] in ids}.values()
        assert names[str(known["id"])] == known["name"]
        assert sum(int(p["amount"]) for p in paid) == round(known["lifetime_value"] * 100)
        assert min((o["ordered_at"][:10] for o in mine), default=None) == known["first_order_date"]
        assert not [o for o in mine if o["status"] == "returned"]  # whether a return lowers the value is open


@pytest.mark.parametrize(("sample", "case"), [(s, c) for s, c in CASES if CONTRACTS[s].get("columns")])
def test_the_tool_data_has_the_agreed_columns(sample, case):
    for server, wanted in CONTRACTS[sample]["columns"].items():
        given = tables(case_doc(sample, case), server)
        for table, columns in wanted.items():
            rows = given.get(table, [])
            assert not rows or set(columns) <= {column for row in rows for column in row}, (server, table)


def test_inputs_lie_beside_their_test():
    """Nothing of the licensed folder is copied into ours."""
    for case, wanted in CONTRACTS["prior-auth"]["cases"].items():
        if wanted.get("from_folder"):
            assert not [p for p in case_dir("prior-auth", case).rglob("*") if p.is_file() and p.name != "case.yaml"]
