"""Drafting takes minutes, so pages start it in the background and ask how it is going."""

import logging
import threading
import uuid

from evalcore.claude_cli import RateLimited
from evalcore.drafting.answers import DraftingError
from evalcore.drafting.new_tests import check_number, draft_tests
from evalcore.store import Store

DRAFTING, DONE, FAILED = "drafting", "done", "failed"
STOPPED = "The drafting was stopped, probably because evalcore was restarted. Start it again."
log = logging.getLogger(__name__)


class DraftJobs:
    """Known only to this process: a job that another one started is over, or nobody could say how it ends."""

    def __init__(self, store: Store):
        self._store = store
        self._lock = threading.Lock()
        self._states: dict[str, dict] = {}
        self._running: dict[str, str] = {}  # folder id to job id

    def start(self, folder_id: str, n: int, model: str | None) -> str:
        """The new job's id, or that of the one that is drafting for this folder already."""
        check_number(n)
        with self._lock:
            if folder_id in self._running:
                return self._running[folder_id]
            job_id = uuid.uuid4().hex
            threading.Thread(target=self._draft, args=(job_id, folder_id, n, model), daemon=True).start()
            self._running[folder_id], self._states[job_id] = job_id, state_of(DRAFTING)
            return job_id

    def state(self, job_id: str) -> dict:
        """{state: drafting | done | failed, reason, cases, dropped, cost_usd}"""
        with self._lock:
            return self._states.get(job_id) or state_of(FAILED, reason=STOPPED)

    def _draft(self, job_id: str, folder_id: str, n: int, model: str | None) -> None:
        try:
            found = draft_tests(self._store, folder_id, n, model)
            state = state_of(DONE, **{name: found[name] for name in ("cases", "dropped", "cost_usd")})
        except (DraftingError, RateLimited) as error:
            state = state_of(FAILED, reason=str(error))
        except Exception as error:
            log.exception("Drafting tests for %s failed", folder_id)
            state = state_of(FAILED, reason=str(error) or type(error).__name__)
        with self._lock:
            self._states[job_id] = state
            del self._running[folder_id]


def state_of(state: str, *, reason: str | None = None, cases=(), dropped=(), cost_usd=None) -> dict:
    return {"state": state, "reason": reason, "cases": list(cases), "dropped": list(dropped), "cost_usd": cost_usd}
