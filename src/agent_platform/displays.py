"""Which entries among the checks of a pull request only show something (ADR-3794 point 4), as the hub knows them.

`gh` names no App with a check, so a reader of its list cannot tell a display of the hub from a check of another App.
The hub knows the App of each check run from GitHub's deliveries and names the displays of a head in its answer of one
pull request (`GET /v1/orgs/{org}/pulls/{owner}/{name}/{number}`, `displays`). `read` asks the hub alone, never GitHub
(KONZEPT E-93), and answers the displays by kind, name and GitHub's time, since `gh` prints no ID either, and the names
the hub keeps as checks. Whatever the hub cannot say leaves both empty with the reason in `unknown`: every entry is
then a check.
"""

from __future__ import annotations

import os
from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass, field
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


@dataclass(frozen=True)
class Displays:
    """The displays of one head, and its checks."""

    entries: Mapping[tuple[str, str, datetime], int] = field(default_factory=dict)
    """How many displays have this kind (`check_run`, `status`), name and time."""
    checks: frozenset[tuple[str, str]] = frozenset()
    """The kind and the name of every entry the hub keeps as a check."""
    unknown: str | None = None
    """Why the hub names none."""


def of_answer(pull: Mapping[str, Any], head: str) -> Displays:
    """The displays in the hub's answer of one pull request, only for exactly the commit `head`."""
    if str(pull.get("head_sha")).lower() != head.lower():
        return Displays(unknown="the hub holds another head")
    found = pull.get("displays")
    if found is None:
        return Displays(unknown="the hub does not know the Apps of this head's checks")
    if not isinstance(found, Mapping) or found.get("app_id") != APP_ID or not isinstance(found.get("entries"), list):
        return Displays(unknown="the hub's answer names no known App")
    entries: Counter[tuple[str, str, datetime]] = Counter()
    for entry in found["entries"]:
        entry = entry if isinstance(entry, Mapping) else {}
        name, at = entry.get("name"), _time(entry.get("at"))
        if not isinstance(name, str):
            return Displays(unknown="the hub's answer names no known App")
        if at is None:
            return Displays(unknown="the hub's answer names no time of a display")
        text = name.strip().lower()
        if text == LIGHT or not text.startswith(OWN_PREFIX):
            entries[(str(entry.get("kind")), name, at)] += 1
    kept = pull.get("checks")
    checks = [check for check in kept if isinstance(check, Mapping)] if isinstance(kept, list) else []
    return Displays(dict(entries), frozenset((str(check.get("kind")), str(check.get("name"))) for check in checks))


def _time(value: object) -> datetime | None:
    try:
        found = datetime.fromisoformat(str(value))
    except ValueError:
        return None
    return None if found.tzinfo is None else found.astimezone(UTC)


def read(repo: str, number: int, head: str, environ: Mapping[str, str] | None = None) -> Displays:
    """The displays of the pull request `number` of `repo` at the commit `head`, from the first organization of this
    account that keeps the repository."""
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
                    return of_answer(pull, head)
        finally:
            account.close()
    except PlatformError as error:
        return Displays(unknown=f"the hub was not asked: {error.code}")
    return Displays(unknown="the hub does not keep this repository")
