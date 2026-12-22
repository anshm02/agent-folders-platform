"""Drafting takes minutes, so pages start it in the background."""

from evalcore import background, cases
from evalcore.drafting.new_tests import check_number, draft_tests
from evalcore.store import Store

TASK = "Drafting tests"
STOPPED = "The drafting was stopped, probably because evalcore was restarted. Start it again."


class DraftJobs:
    def __init__(self, store: Store):
        self._store = store

    @staticmethod
    def place(folder_id: str) -> str:
        """Where `background.latest` finds the last job."""
        return f"drafts of {folder_id}"

    def start(self, folder_id: str, n: int, model: str | None) -> int:
        """The new job's id, or that of the one that is drafting for this folder already."""
        check_number(n)

        def work() -> dict:
            found = draft_tests(self._store, folder_id, n, model)
            return {**found, "cases": [case["id"] for case in found["cases"]]}

        return background.start(self._store, self.place(folder_id), TASK, work)

    def state(self, job_id: int | str) -> dict:
        """{state: drafting | done | failed, reason, cases, dropped, cost_usd}"""
        job = background.get(self._store, job_id) or {"state": background.INTERRUPTED, "result": {}}
        states = {background.WORKING: "drafting", background.INTERRUPTED: "failed"}
        result = job["result"]
        return {
            "state": states.get(job["state"], job["state"]),
            "reason": STOPPED if job["state"] == background.INTERRUPTED else job.get("reason"),
            "cases": [case for case_id in result.get("cases", []) if (case := cases.get(self._store, case_id))],
            "dropped": result.get("dropped", []),
            "cost_usd": result.get("cost_usd"),
        }
