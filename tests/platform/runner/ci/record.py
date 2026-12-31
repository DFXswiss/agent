"""The hub's record of what the CI controller reported (`agent_hub.ghmirror.cireports`) for the tests of the controller:
fed by the requests the controller sent to the GitHub double, as GitHub's deliveries feed the hub. GitHub sends one for
the creation and the end of a check run and for each commit status, and none when a run only changes its text."""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from agent_doubles.ci.github import CiGitHub


class Record:
    def __init__(self, double: CiGitHub, wall: Callable[[], float]) -> None:
        self.double, self.wall = double, wall
        self.delay = 0.0
        """How many seconds a delivery takes from GitHub to the record."""
        self.current = True
        self.kept = True
        """False: the hub cannot tell, as one from before the route."""
        self.down = False
        """The runner or the hub does not answer."""
        self.lose = False
        """The deliveries of what happens now never arrive."""
        self.asked: list[tuple[float, str]] = []
        self.told: list[tuple[float, dict[str, Any]]] = []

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

    async def read(self, _repo: str, sha: str) -> dict[str, Any] | None:
        now = self.wall()
        self.asked.append((now, sha))
        if self.down:
            return None
        if not self.kept:
            return {"kept": False}
        runs: dict[int, dict[str, Any]] = {}
        statuses: dict[str, str] = {}
        for at, fact in self.told:
            if at + self.delay > now or fact["sha"] != sha:
                continue
            if "context" in fact:
                statuses[fact["context"]] = fact["state"]
            else:
                told = datetime.fromtimestamp(at, UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")
                named = {key: fact[key] for key in ("id", "name", "status", "conclusion")}
                runs[fact["id"]] = {**named, "as_of": told}
        return {
            "kept": True,
            "current": self.current,
            "check_runs": [run for _number, run in sorted(runs.items(), reverse=True)],
            "statuses": [{"context": context, "state": state} for context, state in statuses.items()],
        }
