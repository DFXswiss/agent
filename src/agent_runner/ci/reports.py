"""What the CI controller reported on a commit, as the hub holds it (ADR-4550, KONZEPT E-93; the hub's side:
`agent_hub.ghmirror.cireports`).

The controller keeps its check runs in its own file (`ci.check_runs`). Where the file cannot tell - a creation whose
answer never came, a lost file, a commit status from before the check runs - it asks the hub, which holds GitHub's
deliveries; it never reads GitHub for it. The CI area relays the question over the device's hub client
(`agent_runner.ci.area.Area`, op `reports`):

- `HubReports.read`: `GET /v1/device/github-mirror/{owner}/{name}/ci-reports?head_sha=<sha>`. `kept` false: the hub
  cannot tell for this repository. A hub from before the route answers `404 not_found`: the read rests for `OFF_S` and
  answers `kept` false. Any other refusal or a transport failure is `LinkRefused("hub_unavailable")`.
- `reports_of`: the answer in the form the controller reads, None where it says nothing. What it names GitHub has; that
  something is missing there it proves only while it is `current`.

Log lines carry codes only, never the repository."""

from __future__ import annotations

import re
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Protocol

from agent_runner.ci.check_runs import PHASES
from agent_runner.ci.link import LinkRefused
from agent_runner.sync.http import HubRefusal, HubTransportError

TARGET = "/v1/device/github-mirror/{}/ci-reports?head_sha={}"
OFF_S = 300.0
"""How long the read rests after the hub answered that it does not know the route."""
SHA = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")


class Hub(Protocol):
    async def request(self, method: str, target: str, body: object | None = None) -> dict[str, object]: ...


@dataclass(frozen=True)
class OwnRun:
    """A check run of the App on the commit."""

    number: int
    name: str
    phase: str
    conclusion: str | None
    at: float
    """GitHub's time of what the hub knows of it (Unix seconds)."""


@dataclass(frozen=True)
class Reports:
    """What the App reported on a commit, asked for at `at` (Unix seconds)."""

    at: float
    current: bool
    """What is not named here is missing at GitHub as well."""
    runs: tuple[OwnRun, ...]
    """Newest first."""
    statuses: dict[str, str]
    """The newest state of each context."""


def _run(item: object) -> OwnRun | None:
    data = item if isinstance(item, Mapping) else {}
    number, name, phase, at = (data.get(key) for key in ("id", "name", "status", "as_of"))
    if type(number) is not int or not isinstance(name, str) or not isinstance(at, str):
        return None
    try:
        told = datetime.fromisoformat(at).timestamp()
    except ValueError:
        return None
    conclusion = data.get("conclusion")
    # GitHub has more names for a run that waits (`waiting`, `requested`, `pending`)
    known = str(phase) if phase in PHASES else "queued"
    return OwnRun(number, name, known, conclusion if isinstance(conclusion, str) else None, told)


def reports_of(answer: object, at: float) -> Reports | None:
    """The answer of `HubReports.read` asked for at `at`; None where the hub cannot tell or the answer does not fit."""
    if not isinstance(answer, Mapping) or answer.get("kept") is not True:
        return None
    listed, stated = answer.get("check_runs"), answer.get("statuses")
    if not isinstance(listed, list) or not isinstance(stated, list):
        return None
    runs = [_run(item) for item in listed]
    statuses: dict[str, str] = {}
    for item in stated:
        context, state = (item.get("context"), item.get("state")) if isinstance(item, Mapping) else (None, None)
        if isinstance(context, str) and isinstance(state, str):
            statuses[context] = state
    fits = None not in runs and len(statuses) == len(stated)
    found = sorted((run for run in runs if run is not None), key=lambda run: -run.number)
    return Reports(at, fits and answer.get("current") is True, tuple(found), statuses)


@dataclass
class HubReports:
    """The hub's record of the controller's reports (module docstring)."""

    hub: Hub
    log: Callable[[str], None]
    clock: Callable[[], float] = time.monotonic
    off_until: float = field(default=0.0)

    async def read(self, repo: str, sha: str) -> dict[str, Any]:
        """The hub's answer for the commit `sha` of `repo`."""
        if self.clock() < self.off_until:
            return {"kept": False}
        try:
            return await self.hub.request("GET", TARGET.format(repo, sha))
        except HubRefusal as refused:
            if refused.code == "not_found":
                self.off_until = self.clock() + OFF_S
                self.log("runner.ci reports_off")
                return {"kept": False}
            self.log(f"runner.ci reports_failed code={refused.code}")
        except HubTransportError as failed:
            self.log(f"runner.ci reports_failed {failed.describe()}")
        raise LinkRefused("hub_unavailable")
