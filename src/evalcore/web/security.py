"""Who may ask, who may send a form and how large it may be, and the headers of every answer."""

import re
from collections.abc import Callable
from urllib.parse import urlsplit

from starlette.datastructures import Headers, MutableHeaders
from starlette.responses import PlainTextResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from evalcore.web import rendering

THIS_COMPUTER = re.compile(r"(127\.0\.0\.1|localhost)(:\d+)?")
ONLY_READS = ("GET", "HEAD")
MOST_BYTES = 20_000_000  # of a form
HEADERS = {
    "Content-Security-Policy": "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self'; "
    "font-src 'self'; connect-src 'self'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'",
    "X-Content-Type-Options": "nosniff",
    # Not `no-referrer`: browsers then send `Origin: null` with our own forms.
    "Referrer-Policy": "same-origin",
    "Cross-Origin-Resource-Policy": "same-origin",
}


class Guard:
    """Answers only requests to this computer's own name. A website can point its name at 127.0.0.1 and would then
    read the pages; the `Host` header gives it away. A form counts only if one of our own pages sent it.

    `refusal(status, message)` makes the page that says no."""

    def __init__(self, app: ASGIApp, refusal: Callable[[int, str], ASGIApp] | None = None):
        self.app, self.refusal = app, refusal or _refusal

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        async def send_with_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                MutableHeaders(scope=message).update(HEADERS)
            await send(message)

        app, headers = self.app, Headers(scope=scope)
        hosts = headers.getlist("host")
        if len(hosts) != 1 or not THIS_COMPUTER.fullmatch(hosts[0]):
            app = PlainTextResponse("This app answers only on this computer.", 400)
        elif scope["method"] not in ONLY_READS:
            if not _is_from_our_page(headers, hosts[0]):
                app = self.refusal(403, "This was not sent from a page of this app, so nothing was done.")
            elif (body := await _read(receive)) is None:
                app = self.refusal(413, "This is too large to be saved.")
            else:
                receive = _again(body, receive)
        await app(scope, receive, send_with_headers)


def _is_from_our_page(headers: Headers, host: str) -> bool:
    """A website can send a form to this address too, but the browser says where it is from. Our own address is the
    one that this request went to, with its port: another program on this computer is somebody else."""
    ours, origins = f"http://{host}", headers.getlist("origin")
    if origins:
        return origins == [ours]
    referers = headers.getlist("referer")
    return len(referers) == 1 and _origin_of(referers[0]) == ours


def _origin_of(address: str) -> str | None:
    try:
        parts = urlsplit(address)
    except ValueError:
        return None
    return f"{parts.scheme}://{parts.netloc}"


async def _read(receive: Receive) -> bytes | None:
    """The whole body, or None if it is too large. Its size counts, not what it says about it."""
    body, more = bytearray(), True
    while more:
        message = await receive()
        body += message.get("body", b"")
        more = message.get("more_body", False)
        if len(body) > MOST_BYTES:
            return None
    return bytes(body)


def _again(body: bytes, receive: Receive) -> Receive:
    """Gives the app the body that was read already."""
    messages = [{"type": "http.request", "body": body, "more_body": False}]

    async def next_message() -> Message:
        return messages.pop() if messages else await receive()

    return next_message


def _refusal(status: int, message: str) -> ASGIApp:
    return rendering.page("error.html", status=status, message=message, was_sent=True)
