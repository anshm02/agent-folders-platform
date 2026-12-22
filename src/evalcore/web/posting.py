"""What every form has in common: reading what was typed, the one-time key, and where its answer leads."""

import getpass
import hashlib
import json
import re
import uuid
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from typing import Annotated

from fastapi import Depends, HTTPException, Request
from fastapi.responses import RedirectResponse, Response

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

    def content_hash(self) -> str:
        """Of everything but the key."""
        content = {name: values for name, values in self._values.items() if name != "key"}
        return hashlib.sha256(json.dumps(content, sort_keys=True).encode()).hexdigest()


class SentBefore(Refused):
    """Its key was used already, for something else. A page that can hold what was typed shows it again with this
    message. For all others there is `sent_before.html`, with a link to `page` to fill it in again."""

    def __init__(self, page: str):
        super().__init__("This form was already sent, with something else in it. This time nothing was done. "
                         "To do this too, send it again.")  # fmt: skip
        self.page = page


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


def once(store: Store, fields: Fields, page: str, work: Callable[[], Landing | Response]) -> Response:
    """Do the work of a form and go to the page that shows it. Sent again, the same form only leads there again.

    `work` does nothing and returns a page if something in the form is wrong. All or nothing: what it stored before it
    raised is taken back. A ValueError becomes Refused, and so does a form that was sent before with something else in
    it, which is what the browser's Back leads to. `page` is the address of the page that has the form.
    """
    key = fields.one("key")
    if not KEY.fullmatch(key):
        raise Refused(NOT_A_FORM, 400)
    try:
        with store.transaction():
            sent = store.one("SELECT content_hash, leads_to FROM sent_forms WHERE key = ?", (key,))
            if sent is None:
                done = work()
                return done if isinstance(done, Response) else go_to(_note(store, key, fields, done))
    except (ValueError, DraftingError) as error:
        raise Refused(str(error)) from error
    if sent["content_hash"] != fields.content_hash():
        raise SentBefore(page)
    return go_to(sent["leads_to"])


def _note(store: Store, key: str, fields: Fields, landing: Landing) -> str:
    address, notice = landing.address, None
    if landing.notice:
        address += ("&" if "?" in address else "?") + f"notice={key}"
        notice = json.dumps(asdict(landing.notice))
    store.execute("INSERT INTO sent_forms (key, content_hash, leads_to, notice_json, sent_at) VALUES (?, ?, ?, ?, ?)",
                  (key, fields.content_hash(), address, notice, now()))  # fmt: skip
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
