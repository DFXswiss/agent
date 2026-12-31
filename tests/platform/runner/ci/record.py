"""The hub's record of what the CI controller reported and its decisions on creations without an answer
(`agent_hub.ghmirror.cireports`) for the tests of the controller: fed by the requests the controller sent to the GitHub
double, as GitHub's deliveries feed the hub. GitHub sends one for the creation and the end of a check run and for each
commit status, and none when a run only changes its text. What is decided is the hub's own `cireports.decide`; only its
row (`hub.ci_creation`) is kept here, as `HEAR` and `GRANT` write it; the hub decides on nothing else, so a restart of
the hub changes nothing (`tests/platform/hub/contexts/test_mirror_ci_reports.py` checks that row)."""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from agent_doubles.ci.github import CiGitHub
from agent_hub.ghmirror import cireports


class Record:
    def __init__(self, double: CiGitHub, wall: Callable[[], float]) -> None:
        self.double, self.wall = double, wall
        self.delay = 0.0
        """How many seconds a delivery takes from GitHub to the record."""
        self.current = True
        self.kept = True
        """False: the hub does not mirror the repository; it decides on the creations all the same."""
        self.old = False
        """The hub is one from before it decided: the runner's answer names no decision (`ci.reports`)."""
        self.refused = False
        """The hub does not decide for this device (`ci.reports.REFUSED`)."""
        self.down = False
        """The runner or the hub does not answer."""
        self.lose = False
        """The deliveries of what happens now never arrive."""
        self.unheard = 0
        """The answers of the hub that get lost on their way from now on."""
        self.asked: list[tuple[float, str]] = []
        self.told: list[tuple[float, dict[str, Any]]] = []
        self.rows: dict[UUID, cireports.Heard] = {}
        self.decided: list[tuple[str, str | None]] = []
        """Every decision with its reason, oldest first."""

    def saw(self, method: str, path: str, content: bytes, status: int) -> None:
        """A request GitHub carried out."""
        if status >= 300 or method == "GET" or self.lose:
            return
        body = json.loads(content) if content else {}
        if "/statuses/" in path:
            self._tell({"sha": path.rsplit("/", 1)[1], "context": body["context"], "state": body["state"]})
        elif "/check-runs" in path and (method == "POST" or body.get("status") == "completed"):
            number = max(self.double.check_runs) if method == "POST" else int(path.rsplit("/", 1)[1])
            run = self.double.check_runs[number]
            self._tell(
                {
                    "sha": run["head_sha"],
                    "id": number,
                    "name": run["name"],
                    "status": run["status"],
                    "conclusion": run.get("conclusion"),
                }
            )

    def _tell(self, fact: dict[str, Any]) -> None:
        self.told.append((self.wall(), fact))

    def _found(self, sha: str, now: float) -> cireports.Record:
        if not self.kept:
            return cireports.Record()
        runs: dict[int, tuple[int, str, str, str | None, datetime]] = {}
        statuses: dict[str, str] = {}
        for at, fact in self.told:
            if at + self.delay > now or fact["sha"] != sha:
                continue
            if "context" in fact:
                statuses[fact["context"]] = fact["state"]
            else:
                told = datetime.fromtimestamp(at, UTC)
                runs[fact["id"]] = (fact["id"], fact["name"], fact["status"], fact["conclusion"], told)
        newest = tuple(run for _number, run in sorted(runs.items(), reverse=True))
        return cireports.Record(True, self.current, newest, tuple(statuses.items()))

    def _decide(self, item: dict[str, Any], found: cireports.Record, now: datetime) -> dict[str, Any]:
        """One creation as `cireports.judged` takes it."""
        asked = cireports.Asked(**{**item, "id": UUID(item["id"])})
        heard = self.rows.get(asked.id)
        if heard is None:
            sent = now - timedelta(seconds=asked.age)
            heard = cireports.Heard(sent, asked.attempts, now, asked.attempts, None, ())
        elif heard.attempts < asked.attempts:
            granted = max(heard.granted, asked.attempts)
            heard = replace(heard, attempts=asked.attempts, attempted_at=now, granted=granted)
        decision, run, reason = cireports.decide(asked, heard, found, now)
        if decision == "create" and heard.granted <= heard.attempts:
            unproven = (*heard.unproven, asked.report) if reason == "unproven" else heard.unproven
            heard = replace(heard, granted=heard.attempts + 1, reason=reason, unproven=unproven)
        self.rows[asked.id] = heard
        self.decided.append((decision, reason))
        return {"id": item["id"], "attempts": heard.attempts, "decision": decision, "run": run, "reason": reason}

    async def read(self, _repo: str, sha: str, age: int, creations: list[dict[str, Any]]) -> dict[str, Any] | None:
        now = self.wall()
        self.asked.append((now, sha))
        if self.down:
            return None
        if self.old:
            return {"kept": False}
        if self.refused:
            return {"kept": False, "refused": True}
        found, moment = self._found(sha, now), datetime.fromtimestamp(now, UTC)
        decisions = [self._decide(item, found, moment) for item in creations]
        if self.unheard:
            self.unheard -= 1
            return None
        settled = found.current and age >= cireports.SETTLED.total_seconds()
        return {**found.body(), "settled": settled, "creations": decisions}
