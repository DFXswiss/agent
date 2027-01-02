"""What the CI controller reported on a commit, as the hub holds it, and what the hub decides on a creation of a check
run without an answer (ADR-4550, KONZEPT E-93 and E-76; the hub's side: `agent_hub.ghmirror.cireports`).

The controller keeps its check runs in its own file (`ci.check_runs`). Where the file cannot tell - a creation whose
answer never came, a lost file, a commit status from before the check runs - it asks the hub, which holds GitHub's
deliveries; it never reads GitHub for it. The CI area relays the question over the device's hub client
(`agent_runner.ci.area.Area`, op `reports`):

- `HubReports.read`: `POST /v1/device/github-mirror/{owner}/{name}/ci-reports` with the commit, the seconds the
  controller runs, its creations without an answer and the report GitHub refused as a check run. `kept` false: the hub
  has no record of this repository; it decides all the same. A hub from before the route answers `404 not_found`: the
  read rests for `OFF_S` and answers `kept` false without a decision. Any other refusal or a transport failure is
  `LinkRefused("hub_unavailable")`: no refusal decides anything.
- `reports_of`: the answer in the form the controller reads, None where it says nothing.

The controller carries out what the hub answers and holds no time and no rule for it: without an answer it creates
nothing, says nothing in another form and asks again. That a report goes out as a commit status instead is a decision
of the hub as well (`status`, `ci.github.AppGitHub.status`), and a check run GitHub refused is not written again before
the hub answered (`check_runs.Place.refused`). Log lines carry codes only, never the repository."""

from __future__ import annotations

import re
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Protocol

from agent_runner.ci.check_runs import PHASES
from agent_runner.ci.link import LinkRefused
from agent_runner.sync.http import HubRefusal, HubTransportError

TARGET = "/v1/device/github-mirror/{}/ci-reports"
OFF_S = 300.0
"""How long the read rests after the hub answered that it does not know the route."""
SHA = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")
CREATIONS_MAX = 50
"""The creations one question may name (the contract's bound): at most two per name on a commit."""


class Hub(Protocol):
    async def request(self, method: str, target: str, body: object | None = None) -> dict[str, object]: ...


@dataclass(frozen=True)
class OwnRun:
    """A check run of the App on the commit."""

    number: int
    name: str
    phase: str
    conclusion: str | None
    as_of: float | None = None
    """When GitHub last said so (Unix seconds), None where the hub names no time."""


@dataclass(frozen=True)
class Decision:
    """The hub's decision on a creation."""

    attempts: int
    """How often the creation was sent as far as the hub knows; more than the controller's file says after an older one
    was put back."""
    what: str
    """`adopt`, `wait`, `create`, `stop`, `done` or `status`; anything else is no decision this controller knows, so it
    waits."""
    run: int | None
    reason: str | None
    report: str | None = None
    """What the creation or the commit status may say (`create`, `status`)."""


@dataclass(frozen=True)
class Reports:
    """What the App reported on a commit."""

    kept: bool
    """The hub has a record of the repository at all."""
    settled: bool
    """The record is whole for everything written before this controller began."""
    runs: tuple[OwnRun, ...]
    """Newest first."""
    statuses: dict[str, str]
    """The newest state of each context."""
    decisions: dict[str, Decision]
    """By the ID of the creation."""
    as_status: tuple[str, str] | None = None
    """The name and the report GitHub refused as a check run that goes out as a commit status."""


def _time(value: object) -> float | None:
    try:
        return datetime.fromisoformat(value).timestamp() if isinstance(value, str) else None
    except (ValueError, OverflowError):
        return None


def _run(item: object) -> OwnRun | None:
    data = item if isinstance(item, Mapping) else {}
    number, name, phase = (data.get(key) for key in ("id", "name", "status"))
    if type(number) is not int or not isinstance(name, str):
        return None
    conclusion = data.get("conclusion")
    # GitHub has more names for a run that waits (`waiting`, `requested`, `pending`)
    known = str(phase) if phase in PHASES else "queued"
    ended = conclusion if isinstance(conclusion, str) else None
    return OwnRun(number, name, known, ended, _time(data.get("as_of")))


def _told(listed: object) -> dict[str, Decision]:
    found: dict[str, Decision] = {}
    for item in listed if isinstance(listed, list) else []:
        data = item if isinstance(item, Mapping) else {}
        ident, attempts, what, run, reason = (data.get(key) for key in ("id", "attempts", "decision", "run", "reason"))
        if isinstance(ident, str) and type(attempts) is int and isinstance(what, str):
            named, report = run if type(run) is int else None, data.get("report")
            found[ident] = Decision(
                attempts,
                what,
                named,
                reason if isinstance(reason, str) else None,
                report if isinstance(report, str) else None,
            )
    return found


def _as_status(value: object) -> tuple[str, str] | None:
    data = value if isinstance(value, Mapping) else {}
    name, report = data.get("name"), data.get("report")
    if data.get("decision") != "status" or not isinstance(name, str) or not isinstance(report, str):
        return None
    return name, report


def reports_of(answer: object) -> Reports | None:
    """The answer of `HubReports.read`; None where it does not fit. An entry that does not fit leaves the record
    unsettled."""
    if not isinstance(answer, Mapping):
        return None
    decisions, as_status = _told(answer.get("creations")), _as_status(answer.get("refused"))
    if answer.get("kept") is not True:
        return Reports(False, False, (), {}, decisions, as_status)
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
    return Reports(True, fits and answer.get("settled") is True, tuple(found), statuses, decisions, as_status)


@dataclass
class HubReports:
    """The hub's record of the controller's reports (module docstring)."""

    hub: Hub
    log: Callable[[str], None]
    clock: Callable[[], float] = time.monotonic
    off_until: float = field(default=0.0)

    async def read(
        self, repo: str, sha: str, age: int, creations: Sequence[object], refused: Mapping[str, Any] | None
    ) -> dict[str, Any]:
        """The hub's answer for the commit `sha` of `repo`."""
        if self.clock() < self.off_until:
            return {"kept": False}
        body = {"head_sha": sha, "age": age, "creations": list(creations), "refused": refused}
        try:
            return await self.hub.request("POST", TARGET.format(repo), body)
        except HubRefusal as error:
            if error.code == "not_found":
                self.off_until = self.clock() + OFF_S
                self.log("runner.ci reports_off")
                return {"kept": False}
            self.log(f"runner.ci reports_failed code={error.code}")
        except HubTransportError as failed:
            self.log(f"runner.ci reports_failed {failed.describe()}")
        raise LinkRefused("hub_unavailable")
