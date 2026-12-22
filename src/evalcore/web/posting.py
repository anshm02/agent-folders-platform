"""What every form has in common: reading what was typed, the one-time key, and where its answer leads."""

import getpass
import json
import re
import uuid
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from typing import Annotated

from fastapi import Depends, HTTPException, Request
from fastapi.responses import RedirectResponse

from evalcore.drafting import DraftingError
from evalcore.store import Store, now

KEY = re.compile(r"[0-9a-f]{32}")
FORM = "application/x-www-form-urlencoded"
NOT_A_FORM = "This is not what one of our forms sends. Open the page again and send its form."


class Refused(HTTPException):
    """A form that wasn't accepted. The message says why, for the person who sent it."""

    def __init__(self, message: str, status: int = 409):
        super().__init__(status, message)


class Fields:
    """What a form holds, by name. Line breaks are as we store them; browsers send CR LF."""

    def __init__(self, pairs):
        self._values: dict[str, list[str]] = {}
        for name, value in pairs:
            self._values.setdefault(name, []).append(as_lines(value))

    def __iter__(self):
        return iter(self._values)

    def __contains__(self, name: str) -> bool:
        return name in self._values

    def one(self, name: str) -> str:
        return self._values.get(name, [""])[0]

    def all(self, name: str) -> list[str]:
        return self._values.get(name, [])

    def number(self, name: str) -> int:
        """Of a field that the page filled in, so that anything else is no form of ours."""
        found = whole_number(self.one(name))
        if found is None:
            raise Refused(NOT_A_FORM, 400)
        return found


def as_lines(text: str) -> str:
    return text.replace("\r\n", "\n").replace("\r", "\n")


def whole_number(text: str) -> int | None:
    return int(text) if re.fullmatch(r"\s*[0-9]{1,9}\s*", text) else None


async def _read(request: Request) -> Fields:
    if request.headers.get("content-type", "").partition(";")[0].strip().lower() != FORM:
        raise Refused(NOT_A_FORM, 400)
    return Fields((await request.form()).multi_items())


def _read_query(request: Request) -> Fields:
    return Fields(request.query_params.multi_items())


SentFields = Annotated[Fields, Depends(_read)]
QueryFields = Annotated[Fields, Depends(_read_query)]


# --- once


@dataclass
class Notice:
    """What the next page says about it."""

    text: str
    entries: list[str] = field(default_factory=list)
    link: tuple[str, str] | None = None  # its words and address


@dataclass
class Landing:
    address: str
    notice: Notice | None = None


def new_key() -> str:
    """For a form that is being shown."""
    return uuid.uuid4().hex


def once(store: Store, fields: Fields, work: Callable[[], Landing]) -> RedirectResponse:
    """Do the work of a form and go to the page that shows it. Sent again, the same form only leads there again.

    All or nothing: what the work stored before it raised is taken back. A ValueError becomes Refused.
    """
    key = fields.one("key")
    if not KEY.fullmatch(key):
        raise Refused(NOT_A_FORM, 400)
    try:
        with store.transaction():
            sent = store.one("SELECT leads_to FROM sent_forms WHERE key = ?", (key,))
            address = sent["leads_to"] if sent else _do(store, key, work)
    except (ValueError, DraftingError) as error:
        raise Refused(str(error)) from error
    return go_to(address)


def _do(store: Store, key: str, work: Callable[[], Landing]) -> str:
    landing = work()
    address, notice = landing.address, None
    if landing.notice:
        address += ("&" if "?" in address else "?") + f"notice={key}"
        notice = json.dumps(asdict(landing.notice))
    store.execute("INSERT INTO sent_forms (key, leads_to, notice_json, sent_at) VALUES (?, ?, ?, ?)",
                  (key, address, notice, now()))  # fmt: skip
    return address


def go_to(address: str) -> RedirectResponse:
    return RedirectResponse(address, 303)


def _read_notice(request: Request) -> dict | None:
    key = request.query_params.get("notice")
    found = key and request.app.state.store.one("SELECT notice_json FROM sent_forms WHERE key = ?", (key,))
    return json.loads(found["notice_json"] or "null") if found else None


NoticeOf = Annotated[dict | None, Depends(_read_notice)]


def this_person() -> str:
    """Who approves: whoever uses this computer."""
    return getpass.getuser()
