"""What the CI controller reported on a commit, as the hub holds it, and what the hub decides on a creation of a check
run without an answer (ADR-4550, KONZEPT E-93 and E-76; the hub's side: `agent_hub.ghmirror.cireports`).

The controller keeps its check runs in its own file (`ci.check_runs`). Where the file cannot tell - a creation whose
answer never came, a lost file, a commit status from before the check runs - it asks the hub, which holds GitHub's
deliveries; it never reads GitHub for it. The CI area relays the question over the device's hub client
(`agent_runner.ci.area.Area`, op `reports`):

- `HubReports.read`: `POST /v1/device/github-mirror/{owner}/{name}/ci-reports` with the commit, the seconds the
  controller runs and its creations without an answer. `kept` false: the hub has no record of this repository; it
  decides on the creations all the same. A hub from before the route answers `404 not_found`: the read rests for
  `OFF_S` and answers `kept` false without a decision. A hub that will not decide (`REFUSED`: the device does not serve
  the repository, or the ID stands for another creation) is told apart from one that does not answer: the answer is
  `kept` false with `refused`, since waiting alone changes nothing then. Any other refusal or a transport failure is
  `LinkRefused("hub_unavailable")`.
- `reports_of`: the answer in the form the controller reads, None where it says nothing.

The controller carries out what the hub answers and holds no time and no rule for it: without an answer it creates
nothing and asks again; refused it creates nothing either, and its reports go out as commit statuses
(`ci.github.AppGitHub.status`). Log lines carry codes only, never the repository."""

from __future__ import annotations

import re
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Protocol

from agent_runner.ci.check_runs import PHASES
from agent_runner.ci.link import LinkRefused
from agent_runner.sync.http import HubRefusal, HubTransportError

TARGET = "/v1/device/github-mirror/{}/ci-reports"
OFF_S = 300.0
"""How long the read rests after the hub answered that it does not know the route."""
REFUSED = frozenset({"forbidden", "id_conflict"})
"""The refusals with which the hub says that it does not decide on these creations for this device."""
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


@dataclass(frozen=True)
class Decision:
    """The hub's decision on a creation."""

    attempts: int
    """How often the creation was sent as far as the hub knows; more than the controller's file says after an older one
    was put back."""
    what: str
    """`adopt`, `wait`, `create`, `stop` or `done`, and `refused` where the hub does not decide; anything else is no
    decision this controller knows, so it waits."""
    run: int | None
    reason: str | None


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
    refused: bool = False
    """The hub does not decide for this device (`REFUSED`)."""


def _run(item: object) -> OwnRun | None:
    data = item if isinstance(item, Mapping) else {}
    number, name, phase = (data.get(key) for key in ("id", "name", "status"))
    if type(number) is not int or not isinstance(name, str):
        return None
    conclusion = data.get("conclusion")
    # GitHub has more names for a run that waits (`waiting`, `requested`, `pending`)
    known = str(phase) if phase in PHASES else "queued"
    return OwnRun(number, name, known, conclusion if isinstance(conclusion, str) else None)


def _told(listed: object) -> dict[str, Decision]:
    found: dict[str, Decision] = {}
    for item in listed if isinstance(listed, list) else []:
        data = item if isinstance(item, Mapping) else {}
        ident, attempts, what, run, reason = (data.get(key) for key in ("id", "attempts", "decision", "run", "reason"))
        if isinstance(ident, str) and type(attempts) is int and isinstance(what, str):
            named = run if type(run) is int else None
            found[ident] = Decision(attempts, what, named, reason if isinstance(reason, str) else None)
    return found


def reports_of(answer: object) -> Reports | None:
    """The answer of `HubReports.read`; None where it does not fit. An entry that does not fit leaves the record
    unsettled."""
    if not isinstance(answer, Mapping):
        return None
    decisions = _told(answer.get("creations"))
    if answer.get("kept") is not True:
        return Reports(False, False, (), {}, decisions, answer.get("refused") is True)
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
    return Reports(True, fits and answer.get("settled") is True, tuple(found), statuses, decisions)


@dataclass
class HubReports:
    """The hub's record of the controller's reports (module docstring)."""

    hub: Hub
    log: Callable[[str], None]
    clock: Callable[[], float] = time.monotonic
    off_until: float = field(default=0.0)

    async def read(self, repo: str, sha: str, age: int, creations: Sequence[object]) -> dict[str, Any]:
        """The hub's answer for the commit `sha` of `repo`."""
        if self.clock() < self.off_until:
            return {"kept": False}
        body = {"head_sha": sha, "age": age, "creations": list(creations)}
        try:
            return await self.hub.request("POST", TARGET.format(repo), body)
        except HubRefusal as refused:
            if refused.code == "not_found":
                self.off_until = self.clock() + OFF_S
                self.log("runner.ci reports_off")
                return {"kept": False}
            if refused.code in REFUSED:
                self.log(f"runner.ci reports_refused code={refused.code}")
                return {"kept": False, "refused": True}
            self.log(f"runner.ci reports_failed code={refused.code}")
        except HubTransportError as failed:
            self.log(f"runner.ci reports_failed {failed.describe()}")
        raise LinkRefused("hub_unavailable")
