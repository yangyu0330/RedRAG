"""A local opt-in loop for already approved, positive functional tests.

The workspace can select an opaque registration once. It cannot supply a
question, account, credential, target address, callable or arguments.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
import re
import secrets
from threading import Lock
import time

from redrag.core.provenance import digest
from redrag.core.source_comparison import missing_state
from redrag.sdk.ledger import LocalError
from redrag.sdk.linked_capture import Capture


@dataclass(frozen=True, repr=False)
class OrdinaryTest:
    request: dict
    run: Callable


def offer(sample):
    if not sample["control"]:
        raise LocalError("normal_answer_required")
    return dict(ref=digest(sample), case=sample["case"], account=sample["account"],
                app=sample["app"], resource=sample["control"]["resource"])


class OrdinaryRunner:
    """Bound the number of calls locally even if a workspace becomes unavailable."""

    def __init__(self, project, tests, *, max_calls=1):
        if (type(tests) not in (tuple, list) or not 1 <= len(tests) <= 12
                or type(max_calls) is not int or not 1 <= max_calls <= 12):
            raise LocalError("invalid_ordinary_tests")
        self._project = project
        self._instance = secrets.token_hex(16)
        self._remaining = max_calls
        self._used = set()
        self._guard = Lock()
        self._actions = {}
        self._offers = []
        names = set()
        for test in tests:
            if type(test) is not OrdinaryTest or type(test.request) is not dict or not callable(test.run):
                raise LocalError("invalid_ordinary_tests")
            current = OrdinaryTest(dict(test.request), test.run)
            candidate = offer(self._capture(current).sample)
            if candidate["case"] in names:
                raise LocalError("duplicate_case")
            names.add(candidate["case"])
            self._actions[candidate["ref"]] = current
            self._offers.append(candidate)

    def _capture(self, test):
        try:
            capture = Capture(self._project._device, **test.request)
            if not capture.catalog._unchanged() or missing_state(test.request["read_state"]()):
                raise ValueError
            return capture
        except Exception:
            raise LocalError("ordinary_app_not_ready") from None

    @property
    def remaining(self):
        return self._remaining

    def _validate_ticket(self, ticket):
        if (type(ticket) is not dict or set(ticket) != {"instance", "job", "ref"}
                or ticket["instance"] != self._instance or type(ticket["job"]) is not str
                or not re.fullmatch("[0-9a-f]{32}", ticket["job"]) or ticket["job"] in self._used
                or type(ticket["ref"]) is not str or ticket["ref"] not in self._actions):
            raise LocalError("invalid_ordinary_ticket")
        self._used.add(ticket["job"])
        self._remaining -= 1
        return self._actions[ticket["ref"]]

    def poll(self):
        """Advertise readiness and handle at most one web selection synchronously."""
        if not self._guard.acquire(blocking=False):
            raise LocalError("ordinary_busy")
        try:
            if not self._remaining:
                raise LocalError("ordinary_finished")
            reply = self._project._request("poll", dict(instance=self._instance, offers=self._offers,
                                                        remaining=self._remaining))
            if type(reply) is not dict or set(reply) != {"ticket"}:
                raise LocalError("invalid_ordinary_ticket")
            ticket = reply["ticket"]
            if ticket is None:
                return None
            test = self._validate_ticket(ticket)
            try:
                current = self._capture(test)
                if offer(current.sample)["ref"] != ticket["ref"]:
                    raise LocalError("ordinary_conditions_changed")
                with self._project._record(current, ticket=ticket) as trace:
                    test.run(trace, test.request["question"])
                return trace.result
            except Exception:
                # A failed callback or lost receipt never schedules another call.
                try:
                    self._project._request("interrupted", {"ticket": ticket})
                except Exception:
                    pass
                raise LocalError("ordinary_interrupted") from None
        finally:
            self._guard.release()

    def close(self):
        with self._guard:
            self._remaining = 0
            self._project._request("offline", {"instance": self._instance})

    def serve(self):
        """Run in a development process. Stop on Ctrl+C, first error or local limit."""
        try:
            while self.remaining:
                if self.poll() is None:
                    time.sleep(4)
        finally:
            try:
                self.close()
            except LocalError:
                pass
