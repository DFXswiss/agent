"""The hub's record of what the CI controller reported and its decisions on creations without an answer
(`agent_hub.ghmirror.cireports`) for the tests of the controller: fed by the requests the controller sent to the GitHub
double, as GitHub's deliveries feed the hub. GitHub sends one for the creation and the end of a check run and for each
commit status, and none when a run only changes its text. What is decided is the hub's own (`cireports.decide`, `grant`,
`not_served`); only its row (`hub.ci_creation`) is kept here, as `HEAR` and `GRANT` write it; the hub decides on
nothing else, so a restart of the hub changes nothing (`tests/platform/hub/contexts/test_mirror_ci_reports.py` checks
that row)."""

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
        self.served = True
        """False: the hub does not decide for this device (`cireports.SERVED`)."""
        self.foreign = False
        """The IDs stand for creations of another organization (`id_conflict`)."""
        self.down = False
        """The runner or the hub does not answer, or the hub refuses without a decision."""
        self.lose = False
        """The deliveries of what happens now never arrive."""
        self.unheard = 0
        """The answers of the hub that get lost on their way from now on."""
        self.asked: list[tuple[float, str]] = []
        self.told: list[tuple[float, dict[str, Any]]] = []
        self.rows: dict[UUID, cireports.Heard] = {}
        self.decided: list[tuple[str, str | None]] = []
        """Every decision with its reason, oldest first."""
        self.without: list[dict[str, str]] = []
        """The reports GitHub refused as check runs the hub was asked about."""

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
        if self.foreign:
            self.decided.append(("status", "id_conflict"))
            return cireports.told(asked, asked.attempts, "status", reason="id_conflict")
        heard = self.rows.get(asked.id)
        if heard is None:
            sent = now - timedelta(seconds=asked.age)
            heard = cireports.Heard(sent, asked.attempts, now, asked.attempts, None, (), asked.sent)
        elif heard.attempts < asked.attempts:
            granted = max(heard.granted, asked.attempts)
            heard = replace(heard, attempts=asked.attempts, attempted_at=now, granted=granted, sent=asked.sent)
        decision, run, reason = cireports.decide(asked, heard, found, now)
        if decision == "create" and reason is not None:
            heard = cireports.grant(asked, heard, reason)
        self.rows[asked.id] = heard
        self.decided.append((decision, reason))
        return cireports.told(asked, heard.attempts, decision, run, reason)

    async def read(
        self, _repo: str, sha: str, age: int, creations: list[dict[str, Any]], refused: dict[str, str] | None
    ) -> dict[str, Any] | None:
        now = self.wall()
        self.asked.append((now, sha))
        if self.down:
            return None
        if self.old:
            return {"kept": False}
        without = None if refused is None else cireports.Refused(**refused)
        if refused is not None:
            self.without.append(refused)
        if not self.served:
            asked = [cireports.Asked(**{**item, "id": UUID(item["id"])}) for item in creations]
            return cireports.not_served(asked, without)
        found, moment = self._found(sha, now), datetime.fromtimestamp(now, UTC)
        decisions = [self._decide(item, found, moment) for item in creations]
        if self.unheard:
            self.unheard -= 1
            return None
        settled = found.current and age >= cireports.SETTLED.total_seconds()
        body = {**found.body(), "settled": settled, "creations": decisions}
        return {**body, "refused": cireports.without_check_run(without)}
