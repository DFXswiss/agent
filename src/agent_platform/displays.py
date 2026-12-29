"""Which entries among the checks of a pull request only show something (ADR-3794 point 4), as the hub knows them.

`gh` names no App with a check, so a reader of its list cannot tell a display of the hub from a check of another App.
The hub knows the App of each check run from GitHub's deliveries and names the displays of a head in its answer of one
pull request (`GET /v1/orgs/{org}/pulls/{owner}/{name}/{number}`, `displays`). `read` asks the hub alone, never GitHub
(KONZEPT E-93), and answers the displays by name, state and GitHub's time, since `gh` prints no ID either, and the
names and conclusions the hub keeps as checks. Whatever the hub cannot say leaves out what it concerns, with the reason
in `unknown`: every such entry is then a check.

The caller reads GitHub's list first and the hub after it, so the hub may know a display that list does not have yet; a
check of another App with its name would then stand alone in the list and be taken for it. So `read` gets the caller's
time from before the list and names only what the hub had stored `SETTLED_SECONDS` before it.
"""

from __future__ import annotations

import os
import time
from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from agent_platform.account import Account
from agent_platform.errors import PlatformError
from agent_platform.pullstate import Hub
from agent_platform.state import Home

APP_ID = 6080269
"""The one App of DFX Agent (`agent_cli.pr_lifecycle.DISPLAY_APP`)."""
LIGHT = "agent/light-checks"
OWN_PREFIX = "agent/"
"""The names of the App's verdicts, but `LIGHT` (`agent_hub.dfx_app.display`)."""
SETTLED_SECONDS = 10.0
"""How long before the caller's read of GitHub's list the hub must have stored a display: GitHub's list may be a few
seconds behind its own deliveries."""

Entry = tuple[str, str, str, str, datetime]
"""A display as `gh` shows it: its kind (`check_run`), its name, its status and its conclusion in small letters (the
conclusion empty while it has not ended) and GitHub's time of that state (its end, else its start)."""
Clocks = tuple[float, float]
"""`time.monotonic()` and `time.time()` of one moment."""


@dataclass(frozen=True)
class Displays:
    """The displays of one head, and its checks."""

    entries: frozenset[Entry] = frozenset()
    checks: frozenset[tuple[str, str, str, str]] = frozenset()
    """The kind, the name, the status and the conclusion of every entry the hub keeps as a check, the last two in small
    letters and empty where the hub says none."""
    unknown: str | None = None
    """Why the hub names none, or not all."""


def of_answer(pull: Mapping[str, Any], head: str, elapsed: float) -> Displays:
    """The displays in the hub's answer of one pull request, only for exactly the commit `head`; `elapsed` are the
    seconds since the caller began to read GitHub's list."""
    if str(pull.get("head_sha")).lower() != head.lower():
        return Displays(unknown="the hub holds another head")
    found = pull.get("displays")
    if found is None:
        return Displays(unknown="the hub does not know the Apps of this head's checks")
    if not isinstance(found, Mapping) or found.get("app_id") != APP_ID or not isinstance(found.get("entries"), list):
        return Displays(unknown="the hub's answer names no known App")
    read_at = _time(found.get("read_at"))
    if read_at is None:
        return Displays(unknown="the hub's answer names no time of its own")
    entries: list[Entry] = []
    names: Counter[str] = Counter()
    unknown = None
    for item in found["entries"]:
        described = _entry(item)
        if described is None:
            return Displays(unknown="the hub's answer does not describe a display")
        entry, stored = described
        text = entry[1].strip().casefold()
        if entry[0] != "check_run" or (text != LIGHT and text.startswith(OWN_PREFIX)):
            continue
        names[text] += 1
        if (read_at - stored).total_seconds() < elapsed + SETTLED_SECONDS:
            unknown = "a display changed only seconds ago"
            continue
        entries.append(entry)
    kept = pull.get("checks")
    checks = [check for check in kept if isinstance(check, Mapping)] if isinstance(kept, list) else []
    return Displays(
        # of two with one name GitHub may show either, so none is known
        frozenset(entry for entry in entries if names[entry[1].strip().casefold()] == 1),
        frozenset(
            (
                str(check.get("kind")),
                str(check.get("name")),
                str(check.get("status") or "").lower(),
                str(check.get("conclusion") or "").lower(),
            )
            for check in checks
        ),
        unknown,
    )


def _entry(item: object) -> tuple[Entry, datetime] | None:
    """A display of the hub's answer and when the hub stored it; None when a part of it is missing or contradicts
    another."""
    if not isinstance(item, Mapping) or "conclusion" not in item:
        return None
    name, status, conclusion = item.get("name"), item.get("status"), item["conclusion"] or ""
    at, stored = _time(item.get("at")), _time(item.get("stored_at"))
    if not isinstance(name, str) or not isinstance(status, str) or not status or not isinstance(conclusion, str):
        return None
    if at is None or stored is None or (status.lower() == "completed") != bool(conclusion):
        return None
    return (str(item.get("kind")), name, status.lower(), conclusion.lower(), at), stored


def _time(value: object) -> datetime | None:
    try:
        found = datetime.fromisoformat(str(value))
    except ValueError:
        return None
    return None if found.tzinfo is None else found.astimezone(UTC)


def passed(since: Clocks) -> float:
    """The seconds since `since` by the clock that says more: the monotonic one may stand still while the computer
    sleeps, and the wall clock may be set back."""
    return max(time.monotonic() - since[0], time.time() - since[1])


def read(repo: str, number: int, head: str, started: Clocks, environ: Mapping[str, str] | None = None) -> Displays:
    """The displays of the pull request `number` of `repo` at the commit `head`, from the first organization of this
    account that keeps the repository; `started` is from before the caller read GitHub's list."""
    try:
        account = Account.open(Home.from_env(os.environ if environ is None else environ))
        try:
            hub = Hub(account)
            for entry in account.me().get("orgs", []):
                org = str(entry["org_id"])
                if repo.lower() in hub.repos(org):
                    pull = hub.row(org, repo, number)
                    if pull is None:
                        return Displays(unknown="the hub holds no such pull request")
                    return of_answer(pull, head, passed(started))
        finally:
            account.close()
    except PlatformError as error:
        return Displays(unknown=f"the hub was not asked: {error.code}")
    return Displays(unknown="the hub does not keep this repository")
