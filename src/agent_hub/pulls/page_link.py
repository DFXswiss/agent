"""The page line of a pull request opened or edited on GitHub itself (PR-2279; the link at the top of the pull request
text, `docs/platform/pull-request-records.md`): the hub's job `pulls.page_link`.

Every pull request of a repository the platform coordinates carries as the first line of its text the address of its
page (`<public address of the hub>/github/<owner>/<repo>/pull/<number>`). A pull request a session opens or changes
gets it from the device that writes the text (`agent_runner.github.pull_page`, decided by the hub at the registration,
`agent_hub.operations.pullpage`). A pull request a person opened on GitHub directly, and a text changed on GitHub
itself, get it from this job, while the switch `pull_page_link` (`src/agent_hub/features.json`) is on:

- **Noted from the delivery, never read.** The relay of the stored deliveries (`agent_hub.webhooks.relay`) hands every
  `pull_request` delivery of the actions `opened` and `edited` that it hands to the pull reader to `PENDING.note`, with
  the text the payload carries (KONZEPT E-93: only the central synchronizer reads GitHub, and this job reads nothing
  there). `PENDING` keeps, per pull request, the delivery with the highest `seq` only, in memory (`Pending`, at most
  `PENDING_MAX` pull requests; a pull request left out for the bound is counted and logged, and its next delivery
  notes it again). While the switch is off nothing is noted, and the next pass drops what was noted.
- **Settled first.** A noted delivery is taken only `SETTLE_SECONDS` after its arrival, so a later delivery of the same
  pull request - the runner's own second write of a creation, or a person's next edit - replaces it before it is
  judged and the job judges the newest text it knows.
- **One write when the line is not first.** For each settled pull request (at most `LIMIT` a pass, oldest first) the job
  reads in one statement whether its repository is a listed, coordinated repository of an organization the writer acts
  for (`COORDINATED`) and the name the hub keeps of it; when the text's first line is exactly the address (`first`)
  nothing is written (`present`) - so the job's own write, whose `edited` delivery comes back with the line first,
  writes nothing again and nothing loops. Otherwise it writes the text with the line first (`put_first`: every
  leading copy of the line and the blank lines after it taken off, then the line, a blank line and the rest) with one
  `PATCH /repos/{owner}/{repo}/pulls/{number} {body}`, outside every transaction (ADR-1191 section 3).
- **The write path of the hub's coordination.** The writer is the coordination executor's (`agent_hub.coordinator.writes
  .Coordination`): DFX Agent's App over the hub's shared credential provider (`agent_hub.dfx_app.shared`, ADR-1759),
  its role `coordinator` and the operation `pull.text` of `dfx_app.json` (`metadata` read, `pull_requests` write; the
  provider sends only `PATCH .../pulls/{number}` with exactly the field `body`, `provider.WRITES`), only for a
  repository in the organization's scope of ADR-1778 the merge executor keeps (`Coordination.permits`), with the
  installation's one rate guard and request budget (`provider.RateGuard`). While the provider is not ready, acts for no
  organization, or that scope is not known, nothing is read or written (`no_writer`); a repository that is no listed,
  coordinated one of an organization the writer acts for is `not_coordinated`; outside the scope `refused:not_found`.
  Outside production no provider exists (ADR-1759 section 0), so a development or staging hub writes nothing.
- **Outcomes.** `present`, `written`, `not_coordinated`, `no_writer`, `refused:<code>` (nothing was sent, or GitHub
  refused) and `unclear:<code>` (the request was sent without a usable answer); each pull request's outcome is logged
  (`pulls.page_link repo= pr= outcome=`) and never retried by the job - a later delivery of the pull request notes it
  again. A write that overtook a newer edit of a person would lose that edit: the settling and the newest delivery
  keep the window to the seconds between the edit and the write, which GitHub's API cannot close (it has no conditional
  update of a pull request's text).

No Agent API request waits for any of it; the job stores nothing (no table, E-66 holds trivially), and the text of a
pull request is held in memory only until it is judged.
"""

from __future__ import annotations

import logging
import re
import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from agent_hub.coordinator import machine
from agent_hub.coordinator.writes import RATE_LIMITED, SENT, Coordination, Target
from agent_hub.db.pool import transaction
from agent_hub.dfx_app.provider import DfxAppError
from agent_hub.features import PULL_PAGE_LINK
from agent_hub.operations.pullpage import prefix

LOG = logging.getLogger("agent_hub.pulls")
INTERVAL_SECONDS = 5.0
SETTLE_SECONDS = 10.0
"""How long a noted delivery waits before it is judged (module docstring, "Settled first")."""
LIMIT = 50
"""The pull requests one pass judges at most; the rest waits for the next pass."""
PENDING_MAX = 1000
"""The pull requests `PENDING` holds at most (module docstring)."""
ACTIONS = frozenset({"opened", "edited"})
OPERATION = "pull.text"
"""The operation of `dfx_app.json` the job writes with (role `coordinator`)."""
COORDINATED = (
    "SELECT org_id, full_name FROM hub.core_repo WHERE org_id = ANY(%s::uuid[]) AND lower(full_name) = lower(%s)"
    " AND unlisted_at IS NULL AND coordinated AND full_name IS NOT NULL ORDER BY org_id"
)
"""The listed, coordinated repositories of that name in the organizations the writer acts for, with the name the hub
keeps (`core_repo_listed_name`, led by the organization; compared without case as GitHub's names are)."""
PRESENT, WRITTEN, NOT_COORDINATED, NO_WRITER = "present", "written", "not_coordinated", "no_writer"
_CODE = re.compile(r"[^a-z0-9_]")


def _code(kind: str, code: str) -> str:
    """`<kind>:<code>` with the code in lower case, at most 40 characters of `[a-z0-9_]` (as the coordination executor
    names its outcomes)."""
    return f"{kind}:" + (_CODE.sub("_", code.lower())[:40] or "unknown")


@dataclass(frozen=True)
class Noted:
    """A delivery of a pull request's text (module docstring): the repository as the payload names it, the number, the
    text, the delivery's `seq` and its arrival."""

    repo: str
    number: int
    body: str
    seq: int
    at: datetime


def noted_of(event: str, payload: Mapping[str, Any], seq: int, at: datetime) -> Noted | None:
    """The noted delivery of a `pull_request` delivery of the actions `ACTIONS` (module docstring), None for every other
    delivery or one out of form."""
    if event != "pull_request" or payload.get("action") not in ACTIONS:
        return None
    pull, repository = payload.get("pull_request"), payload.get("repository")
    number = pull.get("number") if isinstance(pull, Mapping) else None
    name = repository.get("full_name") if isinstance(repository, Mapping) else None
    body = pull.get("body") if isinstance(pull, Mapping) else None
    if type(number) is not int or number < 1 or not isinstance(name, str) or "/" not in name:
        return None
    if body is not None and not isinstance(body, str):
        return None
    return Noted(name, number, body or "", seq, at)


class Pending:
    """The noted deliveries of one hub process, by pull request (module docstring); thread-safe."""

    def __init__(self, limit: int = PENDING_MAX) -> None:
        self._lock = threading.Lock()
        self._noted: dict[tuple[str, int], Noted] = {}
        self._limit = limit
        self.on = False
        self.left_out = 0

    def switch(self, on: bool) -> None:
        """The switch of this pass: off drops every noted delivery."""
        with self._lock:
            self.on = on
            if not on:
                self._noted.clear()

    def note(self, event: str, payload: Mapping[str, Any], seq: int, at: datetime) -> bool:
        """Note a delivery (module docstring) while the switch is on; whether it was noted. A delivery of a pull
        request noted with a higher `seq` already changes nothing."""
        found = noted_of(event, payload, seq, at) if self.on else None
        if found is None:
            return False
        key = (found.repo.lower(), found.number)
        with self._lock:
            kept = self._noted.get(key)
            if kept is not None and kept.seq >= found.seq:
                return False
            if kept is None and len(self._noted) >= self._limit:
                self.left_out += 1
                LOG.warning("pulls.page_link left_out repo=%s pr=%d (%d noted)", found.repo, found.number, self._limit)
                return False
            self._noted[key] = found
        return True

    def due(self, now: datetime, limit: int = LIMIT) -> list[Noted]:
        """Take the noted deliveries that arrived at least `SETTLE_SECONDS` before `now`, oldest first, at most
        `limit`."""
        with self._lock:
            ready = sorted(
                (found for found in self._noted.values() if found.at <= now - timedelta(seconds=SETTLE_SECONDS)),
                key=lambda found: found.seq,
            )[:limit]
            for found in ready:
                del self._noted[(found.repo.lower(), found.number)]
        return ready

    def __len__(self) -> int:
        with self._lock:
            return len(self._noted)


PENDING = Pending()
"""The noted deliveries of this hub process (module docstring)."""


def _same(line: str, wanted: str) -> bool:
    return line.rstrip(" \t\r") == wanted


def first(body: str | None, line: str) -> bool:
    """Whether the first line of `body` is exactly `line` (up to a trailing carriage return, space or tab); the twin of
    `agent_runner.github.pull_page.first`, which the hub may not import (a test compares them)."""
    return body is not None and _same(body.split("\n")[0], line)


def put_first(body: str | None, line: str) -> str:
    """`body` with `line` first (module docstring); the twin of `agent_runner.github.pull_page.put_first`."""
    lines = (body or "").split("\n")
    at = 0
    while at < len(lines) and _same(lines[at], line):
        at += 1
    if at:
        while at < len(lines) and not lines[at].strip():
            at += 1
    rest = "\n".join(lines[at:])
    return line if not rest.strip() else f"{line}\n\n{rest}"


class TextWriter(Coordination):
    """The coordination executor's writer (`Coordination`) with the one write of this job (module docstring)."""

    def text(self, target: Target, body: str) -> str:
        """`PATCH /repos/{repo}/pulls/{number} {body}` through the provider's role `coordinator` and operation
        `pull.text`: `machine.DONE_WRITE` for GitHub's `200`, else `refused:<code>` or `unclear:<code>` as
        `Coordination` names them."""
        provider = self._source()
        if provider is None:
            return _code("refused", "no_provider")
        try:
            client = provider.role("coordinator").client(OPERATION, target.repo, tenant=target.org)
        except DfxAppError as error:
            return _code("refused", error.code)
        try:
            answer = client.request("PATCH", f"/repos/{target.repo}/pulls/{target.number}", json={"body": body})
        except DfxAppError as error:
            if error.code == RATE_LIMITED:
                return _code("refused", f"http_{error.status}")
            return _code("unclear" if error.code in SENT else "refused", error.code)
        if answer.status == 200:
            return machine.DONE_WRITE
        return _code("unclear" if answer.status >= 500 else "refused", f"http_{answer.status}")


WRITER: list[Any] = [TextWriter()]
"""The job's writer (tests set a double)."""


def _target(pool: Any, noted: Noted, writer: Any) -> Target | str:
    """The pull request to write as the hub keeps its repository, for an organization the writer acts for and whose
    scope it may write; else the outcome (`NO_WRITER` without a statement, `NOT_COORDINATED`, `refused:not_found`)."""
    acting = writer.organizations() if writer.available() and writer.known() else frozenset()
    if not acting:
        return NO_WRITER
    with transaction(pool) as connection:
        rows = connection.execute(COORDINATED, (sorted(acting), noted.repo)).fetchall()
    mine = [(str(row[0]), str(row[1])) for row in rows if str(row[0]).lower() in acting]
    if not mine:
        return NOT_COORDINATED
    org, name = mine[0]
    if not writer.permits(org, name):
        return "refused:not_found"
    return Target(repo=name, number=noted.number, org=org)


def judge(pool: Any, noted: Noted, writer: Any, origin: str) -> str:
    """The outcome of one noted pull request (module docstring)."""
    target = _target(pool, noted, writer)
    if isinstance(target, str):
        return target
    line = prefix(origin, target.repo) + str(noted.number)
    if first(noted.body, line):
        return PRESENT
    outcome = str(writer.text(target, put_first(noted.body, line)))
    return WRITTEN if outcome == machine.DONE_WRITE else outcome


def run_pass(
    pool: Any, now: datetime, writer: Any, *, on: bool, origin: str, pending: Pending | None = None
) -> dict[str, int]:
    """One pass (module docstring); the count of each outcome. Off, it drops every noted delivery and writes nothing."""
    found = PENDING if pending is None else pending
    if not on:
        found.switch(False)
        return {}
    counted: dict[str, int] = {}
    for noted in found.due(now):
        try:
            outcome = judge(pool, noted, writer, origin)
        except Exception:  # one pull request's failure is logged and never stops the others; it is not retried
            LOG.exception("pulls.page_link repo=%s pr=%d failed", noted.repo, noted.number)
            outcome = "failed"
        LOG.info("pulls.page_link repo=%s pr=%d seq=%d outcome=%s", noted.repo, noted.number, noted.seq, outcome)
        counted[outcome] = counted.get(outcome, 0) + 1
    return counted


def run_job(context: Any, clock: Callable[[], datetime] | None = None) -> dict[str, int]:
    """The job `pulls.page_link`: one pass with the job's writer and the hub's public address."""
    now = (clock or context.clock)()
    on = context.config.features.enabled(PULL_PAGE_LINK)
    return run_pass(context.pool, now, WRITER[0], on=on, origin=context.config.public.origin)
