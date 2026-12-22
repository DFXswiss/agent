"""The CI controller's GitHub budgets in the hub's shared view (ADR-1051 sections 2 and 5).

The controller acts through the same App installation as the central executors (the App `dfx-agent`), with rate gates
of its own (`ci.github.AppGitHub.gates`). Every period (`run`) `Budgets.report` collects them like an
executor does (`github.budgets.collect`) together with the App's webhook events (`GET /app` with the App's JWT at the
start and hourly, `read_events`, `AppGitHub.events`) and the open pull requests per GitHub owner of the repositories
it polls (`AppGitHub.owners`), and hands them over the local socket to the CI area of the runner (`budgets`,
`ci.area.Area`), which sends them to the hub and raises the alarms (`github.budgets.exchange`). The hub's view of each
budget is kept on the controller's gates (`github.budgets.take`): its polls are reads and wait below the hub's read
floor (the write reserve) or while the fair share of their session holds them (`ci.github.CI_SESSION`; ADR-1051
addendum of 2026-12-15), its status and check-run writes never.

The reports run in a background task of their own (`run`, started by `controller.serve`, like the daemon's
`github.budgets.run`): every `github.budgets.PERIOD_S`, or the period the hub's last answer named. The controller's
polls, steps and writes never wait for a report, and a report waits for the runner at most `REPORT_TIMEOUT_S`: the
runner waits for the hub up to its control deadline and one resend, and a hung hub must not hold the next report.

A report that surely reached no hub (an older runner without the operation, a body the runner refuses, the hub out of
reach before the report went out - the refusals `NOT_SENT` -, the runner's socket that does not open) gives its counts
back (`github.budgets.give_back`); one the hub may have counted gives nothing back, since the hub adds every report's
counts and a second send would count them twice: no answer within `REPORT_TIMEOUT_S` (the runner goes on with the
report), a connection to the runner that broke after the report went out, and every other refusal of the runner, its
`hub_unconfirmed` (`UNCONFIRMED`) and its `internal` among them. Either way the controller then goes by GitHub's word
alone. A change of that state is one log line (`ci.budgets unanswered=<code>`, `ci.budgets answered`).
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from agent_runner.ci.github import APP_PENDING, GitHubUnavailable
from agent_runner.ci.link import LinkDown, LinkRefused, LinkUnreached
from agent_runner.github import budgets

OP = "budgets"
REPORT_TIMEOUT_S = 15.0
"""How long one report waits for the runner's answer (module docstring): longer than a hub that answers at all needs,
far below the runner's wait for a hub that does not (its control deadline of 60 s and one resend)."""
TIMEOUT = "timeout"
UNCONFIRMED = "hub_unconfirmed"
"""The runner's refusal of a report that went out to the hub without an answer (`github.budgets.Unconfirmed`)."""
NOT_SENT = frozenset({"unknown_op", "request_invalid", "hub_unavailable"})
"""The runner's refusals that come before any report reached the hub (`ci.area.Area.github_budgets`): an older runner
without the operation, a body without the three lists, and a hub that surely did not take the report. Only these give
the counts back; every other refusal - `hub_unconfirmed`, and `internal`, which the link answers for any exception of
the runner's handler, also one after the hub counted the report - may come after the hub counted it."""


@dataclass
class Budgets:
    """The controller's reports of its budgets (module docstring)."""

    github: Any
    link: Any
    log: Callable[[str], None]
    unanswered: str | None = None
    """Why the last report was not taken (None: it was)."""
    events_at: float = float("-inf")
    """When the App's webhook events were last read (`read_events`)."""
    timeout: float = REPORT_TIMEOUT_S
    """The time limit of one report's call to the runner (`REPORT_TIMEOUT_S`)."""
    breakdown: bool = False
    """The hub's last answer named `breakdown: true`, so the next report carries each budget's requests by type,
    endpoint and outcome (`github.budgets.collect`, ADR-1914); the controller's are of the type `ci`."""

    def body(self) -> tuple[dict[str, Any], list[budgets.Taken]]:
        """The report and what it took of each budget. The JWT's gate `APP_PENDING` is never reported: its key names no
        App, so the hub would digest it to the same identity for every controller whose App ID is not known yet and
        merge their budgets; left out of the report, it gets no view of the hub either (`take` keeps views only for
        what a report took). Its counts stay on the gate and move with it to `app:<numeric App ID>`."""
        gates = {key: gate for key, gate in self.github.gates.items() if key != APP_PENDING}
        items, taken = budgets.collect(gates, breakdown=self.breakdown)
        slug, events = getattr(self.github, "slug", None), getattr(self.github, "events", None)
        apps = [] if slug is None or events is None else [{"slug": slug, "events": list(events)}]
        return {"budgets": items, "apps": apps, "owners": self.github.owners()}, taken

    def _state(self, code: str | None) -> None:
        if code != self.unanswered:
            self.log("ci.budgets answered" if code is None else f"ci.budgets unanswered={code}")
        self.unanswered = code

    async def read_events(self) -> None:
        """At the start and every `github.budgets.APPS_S`: the App's webhook events (`AppGitHub.app_slug`, `GET /app`);
        a read GitHub refuses is asked again on the next tick."""
        now = self.github.wall()
        if now - self.events_at < budgets.APPS_S:
            return
        try:
            await self.github.app_slug()
        except GitHubUnavailable as error:
            self.log(f"ci.github_failed call=app_events error={error.kind}")
            return
        self.events_at = now

    async def report(self) -> Mapping[str, Any] | None:
        """One report through the runner (module docstring); the hub's answer, None when it was not taken."""
        await self.read_events()
        body, taken = self.body()
        if not body["budgets"] and not body["apps"] and not body["owners"]:
            return None
        try:
            answer = await asyncio.wait_for(self.link.call(OP, **body), self.timeout)
        except LinkRefused as refused:
            if refused.code in NOT_SENT:  # surely not counted by the hub (`NOT_SENT`)
                budgets.give_back(taken)
            self._state(refused.code)
            return None
        except LinkUnreached:
            budgets.give_back(taken)
            self._state("link_down")
            return None
        except LinkDown:  # the runner may have taken it and sent it to the hub: not given back
            self._state("link_down")
            return None
        except TimeoutError:  # the runner goes on with it after this time limit: not given back
            self._state(TIMEOUT)
            return None
        found: Mapping[str, Any] = answer
        budgets.take(taken, found, self.github.wall())
        self.breakdown = found.get("breakdown") is True
        self._state(None)
        return found

    async def run(self, stopping: asyncio.Event) -> None:
        """The background task of the reports (module docstring) until `stopping`; a report that fails is one log line
        (`ci.budgets_failed`) and the next period tries again."""
        while not stopping.is_set():
            period = budgets.PERIOD_S
            try:
                answer = await self.report()
                if answer is not None:
                    period = budgets.period_of(answer)
            except Exception as error:  # the task stays; the log names the class only
                self.log(f"ci.budgets_failed error={type(error).__name__}")
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(stopping.wait(), period)
