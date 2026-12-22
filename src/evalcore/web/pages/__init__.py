"""The routes, a module for each page or group of pages."""

import logging
from typing import Annotated

from fastapi import Depends, Request

from evalcore.handrun.ingest import ingest
from evalcore.store import Store

log = logging.getLogger(__name__)


def _store(request: Request) -> Store:
    return request.app.state.store


StoreOf = Annotated[Store, Depends(_store)]


def read_inbox(store: StoreOf) -> None:
    """Take in the sessions that the hook has noted. A problem with one never keeps a page from opening."""
    try:
        problems = ingest(store)["problems"]
    except Exception:
        log.exception("The inbox couldn't be read")
        return
    for problem in problems:
        log.warning("The session %s couldn't be read in: %s", problem["entry"], problem["reason"])
