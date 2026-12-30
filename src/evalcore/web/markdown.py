"""Markdown to safe HTML. The only place that makes markup from the text of a folder or a run."""

from collections.abc import Callable
from urllib.parse import urlsplit

import nh3
from markdown_it import MarkdownIt
from markupsafe import Markup, escape

TAGS = {
    "a", "blockquote", "br", "code", "em", "h1", "h2", "h3", "h4", "h5", "h6", "hr", "li", "ol", "p", "pre", "s",
    "strong", "table", "tbody", "td", "th", "thead", "tr", "ul",
}  # fmt: skip
ATTRIBUTES = {"a": {"href", "title"}, "ol": {"start"}}
CLASSES = {"td": {"right"}, "th": {"right"}}
SCHEMES = {"http", "https", "mailto"}


def no_link(address: str) -> str | None:
    return None


def _picture(renderer, tokens, place, options, env) -> str:
    return f"[picture: {escape(tokens[place].content)}]"


_reader = MarkdownIt("commonmark", {"html": False}).enable(["table", "strikethrough"])  # HTML in it stays text
_reader.add_render_rule("image", _picture)


def to_html(
    text: str, link_to: Callable[[str], str | None] = no_link, *, under: int = 0, has_links: bool = True
) -> Markup:
    """`link_to` gives the address for a link to a file beside this one, or None if there is nothing to open.

    Pictures are named, never loaded. `under` is the level of the page's heading above the text: its own come below.
    """
    tokens = _reader.parse(text.encode(errors="replace").decode())  # half an emoji would stop the cleaning
    if not has_links:
        for token in tokens:
            _show_addresses(token.children or [])
    for token in (inner for outer in tokens for inner in outer.children or []):
        if token.type == "link_open":
            address = _address(str(token.attrGet("href") or ""), link_to)
            token.attrs = {**token.attrs, "href": address} if address else {}
    for token in tokens:
        if under and token.type in ("heading_open", "heading_close"):
            token.tag = f"h{min(6, int(token.tag[1]) + under)}"
        if token.type in ("th_open", "td_open"):  # amounts; a style would not be allowed on the page
            token.attrs = {"class": "right"} if token.attrGet("style") == "text-align:right" else {}
    html = _reader.renderer.render(tokens, _reader.options, {})
    return Markup(nh3.clean(html, tags=TAGS, attributes=ATTRIBUTES, allowed_classes=CLASSES, url_schemes=SCHEMES))


def _show_addresses(tokens: list) -> None:
    """Links become their text, followed by the address in brackets if that is something else."""
    start, address = 0, ""
    for place, token in enumerate(tokens):
        if token.type == "link_open":
            start, address = place, str(token.attrGet("href") or "")
            token.type, token.tag, token.nesting, token.content = "text", "", 0, ""
        elif token.type == "link_close":
            said = "".join(inner.content for inner in tokens[start:place])
            known = said in address.removeprefix("mailto:") or not address
            token.type, token.tag, token.nesting, token.content = "text", "", 0, "" if known else f" ({address})"


def _address(href: str, link_to: Callable[[str], str | None]) -> str | None:
    try:
        parts = urlsplit(href)
    except ValueError:
        return None
    if parts.scheme:
        return href if parts.scheme.lower() in SCHEMES else None
    return link_to(parts.path) if parts.path and not parts.netloc else None
