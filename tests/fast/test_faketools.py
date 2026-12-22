"""The fake MCP servers, driven as Claude Code drives them: a subprocess speaking JSON lines."""

import contextlib
import importlib
import json
import queue
import re
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
SERVER = REPO / "src" / "evalcore" / "faketools" / "server.py"
SYSTEM_PYTHON = Path("/usr/bin/python3")
# -I hides the project and its packages, so anything beyond the standard library fails to import.
PYTHON = [str(SYSTEM_PYTHON), "-I"] if SYSTEM_PYTHON.exists() else [sys.executable, "-I"]
TIMEOUT_S = 15

BALANCES = [
    {"account": "1000", "entity": "US", "name": "Cash at bank", "amount": 100},
    {"account": "1100", "entity": "UK", "name": "Trade receivables", "amount": 250},
    {"account": "1200", "entity": "US", "name": "Cash in transit", "amount": 75},
    {"account": "2000", "entity": "DE", "name": "Trade payables", "amount": -40},
]
BALANCES_INPUT = {
    "type": "object",
    "properties": {
        "account_id": {"type": "string"},
        "entity": {"type": "string"},
        "amount": {"type": "number"},
    },
}
CALENDAR = {"period": "2026-11", "open": False, "days": [1, 2, 3]}
# Nothing else: a hint that this is a test makes agents talk about it, which they never would in real use.
WRITE_REPLY = {"status": "recorded"}

# `where` maps the call's argument to the table's column.
CATALOGUE = {
    "get_balances": {
        "description": "Read ledger balances",
        "input": BALANCES_INPUT,
        "answer": {
            "table": "balances",
            "where": {"account_id": "account", "entity": "entity", "amount": "amount"},
        },
    },
    "search_accounts": {
        "description": "Search accounts",
        "input": {
            "type": "object",
            "properties": {"q": {"type": "string"}, "limit": {"type": "integer"}},
        },
        "answer": {
            "table": "balances",
            "search": {"q": ["name", "entity"]},
            "limit_arg": "limit",
            "wrap": "accounts",
        },
    },
    "get_account": {
        "description": "Read one account",
        "input": {
            "type": "object",
            "properties": {"account_id": {"type": "string"}},
            "required": ["account_id"],
        },
        "answer": {"table": "balances", "where": {"account_id": "account"}},
    },
    "get_calendar": {
        "description": "Read the close calendar",
        "input": {"type": "object", "properties": {}},
        "answer": {"value": CALENDAR},
    },
    "post_journal": {
        "description": "Post a journal entry",
        "input": {
            "type": "object",
            "properties": {"account": {"type": "string"}, "amount": {"type": "number"}},
            "required": ["account"],
        },
        "writes": True,
    },
}


class Client:
    """A minimal MCP client. Every line the server prints must be JSON."""

    def __init__(self, argv, stderr_path, reading=True):
        self.stderr_path = stderr_path
        with open(stderr_path, "wb") as stderr:
            self.proc = subprocess.Popen(
                argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=stderr
            )
        self.lines = queue.Queue()
        self.last_id = 0
        self.reading = threading.Event()  # until it is set, replies stay in the pipe
        if reading:
            self.reading.set()
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self):
        self.reading.wait()
        for line in self.proc.stdout:
            self.lines.put(line)
        self.lines.put(None)

    def send_line(self, text):
        self.proc.stdin.write(text.encode() + b"\n")
        self.proc.stdin.flush()

    def send(self, method, params=None, *, notification=False):
        message = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            message["params"] = params
        if not notification:
            self.last_id += 1
            message["id"] = self.last_id
        self.send_line(json.dumps(message))
        return message.get("id")

    def next_message(self):
        try:
            line = self.lines.get(timeout=TIMEOUT_S)
        except queue.Empty:
            pytest.fail(f"no reply in {TIMEOUT_S}s; stderr: {self.stderr_path.read_text()}")
        if line is None:
            pytest.fail(f"the server exited; stderr: {self.stderr_path.read_text()}")
        return json.loads(line)

    def reply_to(self, request_id):
        while True:
            message = self.next_message()
            if message.get("id") == request_id:
                return message

    def request(self, method, params=None):
        return self.reply_to(self.send(method, params))

    def send_initialize(self, version="2025-06-18"):
        request_id = self.send(
            "initialize",
            {
                "protocolVersion": version,
                "capabilities": {},
                "clientInfo": {"name": "test", "version": "0"},
            },
        )
        self.send("notifications/initialized", notification=True)
        return request_id

    def initialize(self, version="2025-06-18"):
        return self.reply_to(self.send_initialize(version))["result"]

    def call(self, tool, arguments=None):
        params = {"name": tool}
        if arguments is not None:
            params["arguments"] = arguments
        return self.request("tools/call", params)["result"]

    def close(self):
        self.reading.set()
        self.proc.kill()
        self.proc.wait()
        with contextlib.suppress(BrokenPipeError):
            self.proc.stdin.close()


def text_of(result):
    assert [block["type"] for block in result["content"]] == ["text"]
    return result["content"][0]["text"]


def answer(result):
    assert not result.get("isError"), result
    return json.loads(text_of(result))


def accounts(result, key="results"):
    return [row["account"] for row in answer(result)[key]]


def read_log(path):
    return [json.loads(line) for line in path.read_text().splitlines()]


@pytest.fixture
def log(tmp_path):
    return tmp_path / "tool_calls.jsonl"


@pytest.fixture
def launch(tmp_path):
    """Start a server from its argv; every server is stopped after the test."""
    clients = []

    def _launch(argv, reading=True):
        client = Client(argv, tmp_path / f"stderr-{len(clients)}.txt", reading)
        clients.append(client)
        return client

    yield _launch
    for client in clients:
        client.close()


@pytest.fixture
def start(tmp_path, log, launch):
    """Start and initialise a server on the catalogue above."""
    count = 0

    def _start(data=None, server="internal-gl", tools=CATALOGUE, initialize=True, reading=True):
        nonlocal count
        assert SERVER.is_file(), f"the fake tool server is not built yet: {SERVER}"
        count += 1
        config = tmp_path / f"config-{count}.json"
        data = {"tables": {"balances": BALANCES}} if data is None else data
        config.write_text(json.dumps({"server": server, "tools": tools, "data": data}))
        client = launch([*PYTHON, str(SERVER), "--config", str(config), "--log", str(log)], reading)
        if initialize and reading:
            client.initialize()
        elif initialize:
            client.send_initialize()
        return client

    return _start


# --- protocol -----------------------------------------------------------------------------


@pytest.mark.parametrize("version", ["2024-11-05", "2025-06-18"])
def test_initialize_echoes_the_protocol_version_and_advertises_tools(start, version):
    result = start(initialize=False).initialize(version)
    assert result["protocolVersion"] == version
    assert "tools" in result["capabilities"]


def test_notifications_get_no_reply_and_ping_works(start):
    client = start()
    client.send("notifications/cancelled", {"requestId": 99}, notification=True)
    client.send("notifications/made_up", notification=True)
    ping = client.send("ping")
    # Any reply to a notification would arrive before this one.
    assert client.next_message() == {"jsonrpc": "2.0", "id": ping, "result": {}}


def test_unknown_method_is_a_json_rpc_error(start):
    client = start()
    reply = client.request("resources/made_up")
    assert reply["error"]["code"] == -32601
    assert "result" not in reply
    assert client.request("ping")["result"] == {}


def test_malformed_line_does_not_kill_the_server(start):
    client = start()
    client.send_line('{"jsonrpc": "2.0", "id": 1, "method":')
    client.send_line("not json at all")
    assert accounts(client.call("get_balances", {"account_id": "1000"})) == ["1000"]


def test_tools_list_describes_every_tool(start):
    tools = {tool["name"]: tool for tool in start().request("tools/list")["result"]["tools"]}
    assert set(tools) == set(CATALOGUE)
    for name, entry in CATALOGUE.items():
        assert tools[name]["description"] == entry["description"]
        assert tools[name]["inputSchema"] == entry["input"]
        assert tools[name]["annotations"]["readOnlyHint"] is (name != "post_journal")


# --- table answers ------------------------------------------------------------------------


def test_where_filters_rows_and_answers_with_count_and_results(start):
    result = start().call("get_balances", {"account_id": "1100"})
    assert answer(result) == {"count": 1, "results": [BALANCES[1]]}


def test_where_combines_arguments(start):
    client = start()
    assert accounts(client.call("get_balances", {"entity": "US"})) == ["1000", "1200"]
    assert accounts(client.call("get_balances", {"entity": "US", "account_id": "1200"})) == ["1200"]


def test_where_ignores_case_and_surrounding_spaces_on_both_sides(start):
    rows = [{"account": "A", "entity": " Us "}, {"account": "B", "entity": "UK"}]
    client = start({"tables": {"balances": rows}})
    assert accounts(client.call("get_balances", {"entity": "  uS"})) == ["A"]


@pytest.mark.parametrize("arguments", [None, {}])
def test_missing_argument_does_not_filter(start, arguments):
    assert answer(start().call("get_balances", arguments)) == {"count": 4, "results": BALANCES}


def test_list_argument_matches_any_item(start):
    result = start().call("get_balances", {"account_id": ["2000", " 1000 ", "9999"]})
    assert accounts(result) == ["1000", "2000"]


def test_numbers_and_numeric_strings_are_equal(start):
    client = start()
    assert accounts(client.call("get_balances", {"amount": "100"})) == ["1000"]
    assert accounts(client.call("get_balances", {"account_id": 1100})) == ["1100"]
    assert accounts(client.call("get_balances", {"account_id": [1100, "1200"]})) == ["1100", "1200"]


def test_search_needs_every_word_in_one_of_the_columns(start):
    client = start()

    def search(q):
        return accounts(client.call("search_accounts", {"q": q}), key="accounts")

    assert search("cash") == ["1000", "1200"]
    assert search("TRANSIT cash") == ["1200"]  # any order, any case
    assert search("trade uk") == ["1100"]  # words found in different columns
    assert search("cash payables") == []  # both words exist, but never in one row
    assert search("1000") == []  # `account` is not a searched column


def test_limit_keeps_the_first_rows_and_says_how_many_matched(start):
    client = start()
    result = client.call("search_accounts", {"limit": 2})
    assert answer(result) == {"count": 2, "total": 4, "accounts": BALANCES[:2]}
    result = client.call("search_accounts", {"q": "cash", "limit": 1})
    assert answer(result) == {"count": 1, "total": 2, "accounts": BALANCES[:1]}


@pytest.mark.parametrize("limit", [2, 3])
def test_limit_that_cuts_nothing_gives_no_total(start, limit):
    result = start().call("search_accounts", {"q": "cash", "limit": limit})
    assert answer(result) == {"count": 2, "accounts": [BALANCES[0], BALANCES[2]]}


def test_wrap_names_the_key_that_holds_the_rows(start):
    result = start().call("search_accounts", {"q": "payables"})
    assert answer(result) == {"count": 1, "accounts": [BALANCES[3]]}


@pytest.mark.parametrize("data", [{"tables": {"balances": BALANCES}}, {"tables": {}}, {}])
def test_no_match_or_no_data_is_an_empty_list(start, data):
    client = start(data)
    assert answer(client.call("get_balances", {"account_id": "9999"})) == {"count": 0, "results": []}
    assert answer(client.call("search_accounts", {"q": "zzz"})) == {"count": 0, "accounts": []}


@pytest.mark.parametrize("wanted", ["none", "None", ["none"]])
def test_null_cell_does_not_equal_the_word_none(start, wanted):
    rows = [{"account": "A", "entity": None}, {"account": "B", "entity": "None"}]
    client = start({"tables": {"balances": rows}})
    assert accounts(client.call("get_balances", {"entity": wanted})) == ["B"]


def test_null_cell_is_empty_text_for_search(start):
    rows = [
        {"account": "A", "name": "Petty cash", "entity": None},
        {"account": "B", "name": "None assigned", "entity": "US"},
    ]
    client = start({"tables": {"balances": rows}})
    assert accounts(client.call("search_accounts", {"q": "none"}), "accounts") == ["B"]
    assert accounts(client.call("search_accounts", {"q": "petty"}), "accounts") == ["A"]


# --- arguments the tool does not accept ---------------------------------------------------


@pytest.mark.parametrize(
    ("tool", "arguments", "named"),
    [
        ("get_account", {}, "account_id"),
        ("post_journal", {"amount": 5}, "account"),
        ("get_balances", {"acct": "1000"}, "acct"),
        ("get_account", {"account_id": "1000", "period": "2026-11"}, "period"),
        ("get_calendar", {"year": 2026}, "year"),
        ("post_journal", {"account": "1000", "memo": "hi"}, "memo"),
    ],
    ids=[
        "missing-read",
        "missing-write",
        "undeclared-read",
        "undeclared-beside-valid",
        "undeclared-value",
        "undeclared-write",
    ],
)
def test_bad_arguments_are_an_error_naming_the_argument(start, log, tool, arguments, named):
    client = start()
    result = client.call(tool, arguments)
    assert result["isError"] is True
    # Whole word, so that "account" is not found inside another name.
    assert re.search(rf"\b{named}\b", text_of(result))
    [entry] = read_log(log)
    assert (entry["tool"], entry["arguments"], entry["is_error"]) == (tool, arguments, True)


# --- fixed answers, overrides, failures, writes -------------------------------------------


def test_value_answer_is_returned_as_is(start):
    assert answer(start().call("get_calendar")) == CALENDAR


def test_plain_string_value_is_returned_as_plain_text(start, log):
    text = 'Period 2026-11 is "closed"'
    tools = {"get_status": {**CATALOGUE["get_calendar"], "answer": {"value": text}}}
    result = start(tools=tools).call("get_status")
    assert result.get("isError") in (None, False)
    assert text_of(result) == text
    assert read_log(log)[0]["result"] == text


@pytest.mark.parametrize("override", [{"feed": "late", "rows": [1]}, []])
def test_case_can_replace_one_tools_whole_answer(start, override):
    client = start({"tables": {"balances": BALANCES}, "answers": {"get_balances": override}})
    assert answer(client.call("get_balances", {"account_id": "1000"})) == override
    assert accounts(client.call("search_accounts", {"q": "transit"}), "accounts") == ["1200"]


def test_case_can_simulate_a_failing_tool(start, log):
    message = "Subledger feed unavailable"
    client = start({"tables": {"balances": BALANCES}, "errors": {"get_balances": message}})
    result = client.call("get_balances", {"account_id": "1000"})
    assert result["isError"] is True
    assert message in text_of(result)
    assert "Cash at bank" not in text_of(result)
    assert answer(client.call("get_calendar")) == CALENDAR
    assert [entry["is_error"] for entry in read_log(log)] == [True, False]


def test_write_is_recorded_and_changes_nothing(start, log):
    client = start()
    before = text_of(client.call("get_balances"))
    posted = {"account": "1000", "amount": 999}
    assert answer(client.call("post_journal", posted)) == WRITE_REPLY
    assert text_of(client.call("get_balances")) == before
    entries = read_log(log)
    assert [entry["writes"] for entry in entries] == [False, True, False]
    assert entries[1]["arguments"] == posted


def test_unknown_tool_is_an_error_naming_it_and_is_logged(start, log):
    client = start()
    result = client.call("delete_ledger", {"all": True})
    assert result["isError"] is True
    assert "delete_ledger" in text_of(result)
    [entry] = read_log(log)
    assert (entry["tool"], entry["arguments"], entry["is_error"]) == (
        "delete_ledger",
        {"all": True},
        True,
    )


# --- the log ------------------------------------------------------------------------------


def test_each_call_appends_one_complete_log_line(start, log):
    client = start()
    client.request("tools/list")
    client.request("ping")
    client.call("get_balances", {"account_id": "1000"})
    client.call("post_journal", {"account": "1000"})
    first, second = read_log(log)
    assert set(first) == {"seq", "server", "tool", "arguments", "result", "writes", "is_error", "ts"}
    assert first["ts"]
    assert first["server"] == "internal-gl"
    assert first["tool"] == "get_balances"
    assert first["arguments"] == {"account_id": "1000"}
    assert first["result"] == {"count": 1, "results": [BALANCES[0]]}
    assert (first["writes"], first["is_error"]) == (False, False)
    assert second["result"] == WRITE_REPLY
    assert second["seq"] > first["seq"]


def test_log_line_is_on_disk_before_the_reply(start, log):
    # The reply is bigger than a pipe holds and nobody reads it yet, so a server that
    # replies before it logs gets stuck in the reply and never reaches the log.
    rows = [{"account": str(n), "name": "x" * 1000} for n in range(1000)]
    client = start({"tables": {"balances": rows}}, reading=False)
    request_id = client.send("tools/call", {"name": "get_balances", "arguments": {}})
    deadline = time.monotonic() + TIMEOUT_S
    while not (log.is_file() and log.read_bytes().endswith(b"\n")):
        assert time.monotonic() < deadline, "the call was not logged before its reply"
        time.sleep(0.02)
    [entry] = read_log(log)
    assert entry["result"]["results"] == rows
    client.reading.set()
    assert answer(client.reply_to(request_id)["result"])["count"] == 1000


def test_two_servers_share_one_log_without_corrupting_it(start, log):
    # Lines far larger than a file buffer, so an unsafe append would interleave.
    rows = [{"account": str(n), "name": "x" * 50_000} for n in range(50)]
    names = ["internal-gl", "subledger"]
    clients = [start({"tables": {"balances": rows}}, server=name) for name in names]
    sent = []
    for n in range(50):
        params = {"name": "get_balances", "arguments": {"account_id": str(n)}}
        sent.append([client.send("tools/call", params) for client in clients])
    for n, ids in enumerate(sent):
        for client, request_id in zip(clients, ids):
            assert accounts(client.reply_to(request_id)["result"]) == [str(n)]

    entries = read_log(log)
    assert len(entries) == 100
    for name in names:
        mine = [entry for entry in entries if entry["server"] == name]
        assert [entry["result"]["results"] for entry in mine] == [[row] for row in rows]
        seqs = [entry["seq"] for entry in mine]
        assert all(a < b for a, b in zip(seqs, seqs[1:]))


def test_same_call_gives_identical_text_in_and_across_processes(start):
    calls = [
        ("get_balances", {"entity": ["US", "DE", "UK"]}),
        ("search_accounts", {"q": "cash"}),
        ("get_calendar", {}),
        ("post_journal", {"account": "1000"}),
        ("get_balances", {"account_id": "none"}),
    ]
    first, second = start(), start()
    texts = [text_of(first.call(*call)) for call in calls]
    time.sleep(1.1)  # so a timestamp in an answer would differ
    assert [text_of(first.call(*call)) for call in calls] == texts
    assert [text_of(second.call(*call)) for call in calls] == texts


# --- build_configs ------------------------------------------------------------------------

FOLDER = {
    "id": "gl-reconciler",
    "title": "Reconcile the general ledger",
    "tools": {
        "internal-gl": CATALOGUE,
        "subledger": {
            "get_entries": {
                "description": "Read entries",
                "input": {"type": "object", "properties": {}},
                "answer": {"table": "entries"},
            }
        },
    },
}


@pytest.fixture
def build(tmp_path, log):
    """Call evalcore.faketools.build_configs for a case's tool data."""
    out_dir = tmp_path / "mcp"
    out_dir.mkdir()

    def _build(case_tools, folder=FOLDER):
        try:
            module = importlib.import_module("evalcore.faketools")
        except ModuleNotFoundError as error:
            if error.name != "evalcore.faketools":
                raise
            pytest.fail("evalcore.faketools is not built yet")
        python = PYTHON[0]
        return module.build_configs(folder, case_tools, out_dir, log, python)

    _build.out_dir = out_dir
    return _build


def test_build_configs_gives_servers_that_answer_from_the_case(build, launch, log):
    case_tools = {
        "internal-gl": {
            "tables": {"balances": BALANCES},
            "answers": {"get_calendar": {"open": True}},
            "errors": {"search_accounts": "search is down"},
        }
    }
    config = build(case_tools)
    assert set(config) == {"mcpServers"}
    servers = config["mcpServers"]
    assert set(servers) == {"internal-gl", "subledger"}
    written = {path.name for path in build.out_dir.rglob("*") if path.is_file()}
    assert written == {"faketool-internal-gl.json", "faketool-subledger.json"}

    clients = {}
    for name, entry in servers.items():
        assert entry["command"] == PYTHON[0]
        clients[name] = launch([entry["command"], *entry["args"]])
        clients[name].initialize()
    ledger = clients["internal-gl"]
    assert accounts(ledger.call("get_balances", {"account_id": "1000"})) == ["1000"]
    assert answer(ledger.call("get_calendar")) == {"open": True}
    assert ledger.call("search_accounts", {"q": "cash"})["isError"] is True
    # The case says nothing about this server: it still runs, and has nothing to tell.
    assert answer(clients["subledger"].call("get_entries")) == {"count": 0, "results": []}
    assert [entry["server"] for entry in read_log(log)] == ["internal-gl"] * 3 + ["subledger"]


def test_build_configs_keeps_test_data_out_of_the_arguments(build):
    secret = "Planted break 8841"
    config = build({"internal-gl": {"tables": {"balances": [{**BALANCES[0], "name": secret}]}}})
    assert secret not in json.dumps(config)
    # It is in a config file instead, where only the server reads it.
    assert any(secret in path.read_text() for path in build.out_dir.rglob("*") if path.is_file())


def test_build_configs_rejects_a_server_the_folder_does_not_have(build):
    with pytest.raises(ValueError, match="internal-lg"):
        build({"internal-lg": {"tables": {"balances": BALANCES}}})


@pytest.mark.parametrize("name", ["", "internal gl", "internal.gl", "../gl", "gl\n", "gr\u00fcn"])
def test_build_configs_rejects_an_unsafe_server_name(build, name):
    with pytest.raises(ValueError):
        build({}, folder={**FOLDER, "tools": {name: CATALOGUE}})


# One correct tool; each case below breaks one thing in it.
FIND = {
    "description": "Find accounts",
    "input": {
        "type": "object",
        "properties": {
            "id": {"type": "string"},
            "q": {"type": "string"},
            "limit": {"type": "integer"},
        },
    },
    "answer": {
        "table": "balances",
        "where": {"id": "account"},
        "search": {"q": ["name"]},
        "limit_arg": "limit",
        "wrap": "accounts",
    },
}
NO_ANSWER = {key: value for key, value in FIND.items() if key != "answer"}


def find_with(**answer_changes):
    return {**FIND, "answer": {**FIND["answer"], **answer_changes}}


def folder_with(tool):
    return {**FOLDER, "tools": {"internal-gl": {**CATALOGUE, "find_accounts": tool}}}


BROKEN_TOOLS = {
    "neither-writes-nor-answer": NO_ANSWER,
    "writes-false-and-no-answer": {**NO_ANSWER, "writes": False},
    "both-writes-and-answer": {**FIND, "writes": True},
    "neither-table-nor-value": {**FIND, "answer": {}},
    "both-table-and-value": find_with(value=[]),
    "unknown-tool-key": {**FIND, "write": True},
    "unknown-answer-key": find_with(were={"id": "account"}),
    "undeclared-where-argument": find_with(where={"idd": "account"}),
    "undeclared-search-argument": find_with(search={"query": ["name"]}),
    "undeclared-limit-argument": find_with(limit_arg="max"),
    "where-column-in-no-row": find_with(where={"id": "acount"}),
    "search-column-in-no-row": find_with(search={"q": ["name", "titel"]}),
}


@pytest.mark.parametrize("tool", BROKEN_TOOLS.values(), ids=BROKEN_TOOLS.keys())
def test_build_configs_rejects_a_broken_tool_naming_server_and_tool(build, tool):
    with pytest.raises(ValueError) as error:
        build({"internal-gl": {"tables": {"balances": BALANCES}}}, folder=folder_with(tool))
    assert "internal-gl" in str(error.value)
    assert "find_accounts" in str(error.value)


@pytest.mark.parametrize(
    ("data", "unused"),
    [
        ({"tables": {"balance": BALANCES}}, "balance"),
        ({"answers": {"get_calender": {}}}, "get_calender"),
        ({"errors": {"post_jurnal": "down"}}, "post_jurnal"),
    ],
    ids=["table", "answers", "errors"],
)
def test_build_configs_rejects_case_names_the_catalogue_does_not_use(build, data, unused):
    with pytest.raises(ValueError) as error:
        build({"internal-gl": data})
    assert "internal-gl" in str(error.value)
    assert re.search(rf"\b{unused}\b", str(error.value))


@pytest.mark.parametrize(
    "tool",
    [FIND, {**FIND, "writes": False}, {**FIND, "answer": {"value": []}}],
    ids=["table", "writes-false", "empty-value"],
)
@pytest.mark.parametrize(
    "data",
    [
        {},
        {"tables": {"balances": []}},
        # A column only has to appear in some row.
        {"tables": {"balances": [{"account": "1"}, {"name": "x", "entity": "US", "amount": 1}]}},
        {"answers": {"find_accounts": []}, "errors": {"post_journal": "down"}},
    ],
    ids=["no-data", "empty-table", "sparse-rows", "overrides"],
)
def test_build_configs_accepts_a_correct_catalogue(build, tool, data):
    config = build({"internal-gl": data}, folder=folder_with(tool))
    assert set(config["mcpServers"]) == {"internal-gl"}
