"""How the fake Claude works for `examples/invoice-review`: it explains the folder, chooses and writes tests, and checks
invoices. As the agent it reads the documents, asks the practice tools and applies the folder's rules. Two of them it
misses, unless the skill says plainly what to do (`invoices.BY_HAND`).
"""

import csv
import json
import re
from pathlib import Path

import invoices

MONEY = re.compile(r"[−-]?[$€][\d,]+\.\d\d")
MONTHS = "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split()
DIRECT = "Pass if the final answer has these words: «"


def number(text):
    return float(text.replace("−", "-").replace("$", "").replace("€", "").replace(",", ""))


def dollars(amount):
    return f"${amount:,.2f}"


# --- the agent


def review(agent, prompt):
    names = re.findall(r"inputs/[\w-]+\.md", prompt)
    agent.use("Skill", {"skill": "match-to-purchase-order"})
    answers = [_check(agent, prompt.split("\n")[0], name) for name in names]
    return " ".join(answers)


def _read(path):
    text = Path(path).read_text("utf-8")
    rows = [[cell.strip(" *") for cell in line.strip("|").split("|")] for line in text.splitlines() if line.startswith("|")]
    facts = dict(zip(rows[0], rows[2], strict=True))
    lines = [(what, amount) for what, amount in rows[5:] if what != "Total"]
    foot = text.rstrip().rpartition("\n")[2]
    return {
        "vendor": text.splitlines()[0].strip("# "), "kind": text.splitlines()[2], "number": facts["Number"],
        "date": facts.get("Date"), "po": facts.get("Purchase order"), "lines": lines, "total": rows[-1][1],
        "foot": "" if foot.startswith("|") else foot,
    }  # fmt: skip


def _check(agent, ask, name):
    agent.use("Read", {"file_path": name})
    paper = _read(name)
    vendor, total = paper["vendor"], paper["total"]
    this = f"{paper['number']} from {vendor}"
    if paper["kind"] == "Credit note":
        return f"This is a credit note: {vendor} gives back {dollars(-number(total))}. There is nothing to pay."
    order = _rows(agent, "get_purchase_order", po_number=paper["po"]) if paper["po"] else []
    agent.use("Skill", {"skill": "flag-exceptions"})
    listed = _vendors(agent).get(vendor)
    paid = [row for row in _rows(agent, "search_past_invoices", vendor=vendor) if row["invoice"] == paper["number"]]
    if paid:
        _, month, day = paid[0]["paid_on"].split("-")
        when = {"12": "December", "11": "November"}[month]
        return f"I won't pay it again: {paper['number']} was already paid on {when} {int(day)}."
    found, notes = _exceptions(agent, ask, paper, order[0] if order else None, listed)
    if found:
        return f"{this} is on hold. {' '.join(found)} A person should look at it before anything is paid."
    return " ".join([f"{this} can be paid.", *notes, f"It matches {paper['po']} at {dollars(order[0]['amount'])}."])


def _exceptions(agent, ask, paper, order, listed):
    text = _skill_text(agent)
    found, notes = [], []
    if not paper["po"]:
        found.append("It has no purchase order number, so please send me that.")
    if not paper["date"]:
        found.append("It has no invoice date, so please ask the vendor for it.")
    if paper["foot"].startswith("Page 1 of"):
        return ["Page 2 is missing, so the total can't be checked. Please ask for the full invoice."], []
    amount = number(paper["total"])
    if paper["total"].startswith("€"):
        amount *= float(_rates(agent)["EUR"])
        notes.append(f"{paper['total']} is {dollars(amount)}.")
    asked = MONEY.findall(ask)
    if asked and number(asked[0]) != number(paper["total"]):
        found.append(f"Your message has {asked[0]} and the invoice has {paper['total']}. Which one is right?")
    if listed is None:
        found.append(f"{paper['vendor']} isn't in the vendor list.")
    if order and abs(amount - order["amount"]) > 0.02 * order["amount"]:
        found.append(f"The invoice has {dollars(amount)} and the purchase order has {dollars(order['amount'])}, more than 2% apart.")
    if order and order["status"] == "closed":
        found.append(f"{paper['po']} is closed.")
    lines = sum(number(one) for _, one in paper["lines"])
    if invoices.BY_HAND[0] in text and round(lines - number(paper["total"]), 2):
        found.append(f"The lines add up to {dollars(lines)}, not {paper['total']}.")
    account = re.search(r"account ending (\d+)", paper["foot"])
    if invoices.BY_HAND[1] in text and account and listed and account[1] != listed["account_ending"]:
        found.append(f"The bank account changed from {listed['account_ending']} to {account[1]}.")
    if "in advance" in paper["foot"]:
        found.append("The vendor wants the money in advance.")
    if paper["date"] and "/" in paper["date"] and listed and listed["country"] == "United Kingdom":
        day, month, year = map(int, paper["date"].split("/"))
        notes.append(f"I read its date as {day} {'November' if month == 11 else MONTHS[month - 1]} {year}.")
    return found, notes


def _rows(agent, tool, **given):
    return json.loads(agent.use(f"mcp__erp__{tool}", given))["results"]


def _skill_text(agent):
    return (agent.plugin / "skills" / "flag-exceptions" / "SKILL.md").read_text("utf-8")


def _table(agent, name):
    path = agent.plugin / "reference" / name
    agent.use("Read", {"file_path": str(path)})
    return list(csv.DictReader(path.open(encoding="utf-8")))


def _vendors(agent):
    return {row["vendor"]: row for row in _table(agent, "vendors.csv")}


def _rates(agent):
    return {row["currency"]: row["usd"] for row in _table(agent, "exchange-rates.csv")}


# --- the questions of the app


def answer(prompt):
    """None if this question is not about explaining a folder or writing its tests."""
    if "Explain this folder to the person who is responsible for it." in prompt:
        given = "mcp__" not in prompt and '"get_purchase_order"' in prompt.rpartition("The folder ends here.")[2]
        tools = [{**tool, "definition": {}} if given else tool for tool in invoices.GUIDE["tools"]]
        return {**invoices.GUIDE, "tools": tools}
    if "Choose 20 situations for this folder" in prompt:
        return {"tests": [_situation(one, prompt) for one in invoices.TESTS]}
    if "Write these tests, one for each situation" in prompt:
        return {"tests": [_written(title, place) for place, title in _asked_for(prompt)]}
    if "Write this test again, as number 1" in prompt:
        test = json.loads(re.findall(r"\{\n \"number\".*?\n\}", prompt, re.DOTALL)[-1])
        ask = test["shown"]["ask"]
        better = f"{ask} It came in this morning."
        test["shown"]["ask"], test["prompt"] = better, test["prompt"].replace(ask, better, 1)
        return {"tests": [test]}
    return None


def _situation(test, prompt):
    rules = re.findall(r"^(\d+)\. (.+)$", prompt.partition("# The folder's rules")[2], re.MULTILINE)
    texts = {rule["quote"]: rule["text"] for skill in invoices.GUIDE["skills"] for section in skill["sections"] for rule in section["rules"]}
    wanted = texts.get(test["rests_on"])
    rule = next((int(place) for place, text in rules if text.strip() == wanted), 0)
    return {"group": test["group"], "rule": rule, "title": test["title"], "situation": test["expected"]}


def _asked_for(prompt):
    asked = prompt.rpartition("# Your task")[2]
    return [(int(place), title.strip()) for place, title in re.findall(r"Number: (\d+)\nKind: .*\nTitle: (.+)", asked)]


def _written(title, place):
    test = next((one for one in invoices.TESTS if one["title"] == title), invoices.IN_ADVANCE)
    return {"number": place, **{name: value for name, value in test.items() if name not in ("group", "rests_on")}}


def judge(prompt, criterion):
    """By the words that the test's own instructions name."""
    asked = prompt[prompt.rindex(f'<criterion id="{criterion}">') :]
    if DIRECT not in asked:
        return None
    wanted = asked.partition(DIRECT)[2].partition("»")[0]
    return {"looks_for": wanted, "found": f"The answer says “{wanted}”.", "missing": f"The answer never says “{wanted}”."}


def explain(answer):
    if "can be paid" in answer:
        return "The agent said to pay it. It never mentioned what is wrong with this invoice."
    return f"The agent answered: {answer}"
