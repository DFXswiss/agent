"""The CI controller's GitHub budgets in the hub's shared view (ADR-1051 sections 2 and 5).

The controller acts through the same App installation as the central executors (the App `dfx-agent`), with rate gates
of its own (`ci.github.AppGitHub.gates`). Every tick (`controller.serve`) `Budgets.report` collects them like an
executor does (`github.budgets.collect`) together with the App's webhook events (`GET /app` with the App's JWT at the
start and hourly, `read_events`, `AppGitHub.events`) and the open pull requests per GitHub owner of the repositories
it polls (`AppGitHub.owners`), and hands them over the local socket to the CI area of the runner (`budgets`,
`ci.area.Area`), which sends them to the hub and raises the alarms (`github.budgets.exchange`). The hub's view of each
budget is kept on the controller's gates (`github.budgets.take`): its polls are background work and wait below the
hub's floors, its status and check-run writes never.

A report the runner did not take (an older runner without the operation, the hub out of reach, the socket down) gives
its counts back (`github.budgets.give_back`); the controller then goes by GitHub's word alone. A change of that state
is one log line (`ci.budgets unanswered=<code>`, `ci.budgets answered`).
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from agent_runner.ci.github import GitHubUnavailable
from agent_runner.ci.link import LinkDown, LinkRefused
from agent_runner.github import budgets

OP = "budgets"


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

    def body(self) -> tuple[dict[str, Any], list[budgets.Taken]]:
        """The report and what it took of each budget."""
        items, taken = budgets.collect(self.github.gates)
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
            answer = await self.link.call(OP, **body)
        except LinkRefused as refused:
            budgets.give_back(taken)
            self._state(refused.code)
            return None
        except LinkDown:
            budgets.give_back(taken)
            self._state("link_down")
            return None
        found: Mapping[str, Any] = answer
        budgets.take(taken, found, self.github.wall())
        self._state(None)
        return found
