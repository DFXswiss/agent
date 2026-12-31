"""The check runs with which the hub's CI controller reports the checks of a head (ADR-4550): `agent/<check>` for each
check of the definition and their aggregate `agent/ci`.

The provider's operation `ci.checks` sends only what `refusal` lets through. These check runs are verdicts, which the
merge counts, so the operation can write no other one: not the approval's (`agent/approval`), not the entry of the light
checks (`agent/light-checks`, which `run.display` alone writes), not `agent/hub` or `agent/migrations`, which the hub
writes as commit statuses, and no name without `agent/`, so none of `display.VERDICTS` either. Every change of a check
run names it again: GitHub would rename the check run of another verdict, and never turn it green under its own name.

A check run that passes or fails says under which definition it did (`external_id`, its digest). Only the end of a check
run that has no result, `cancelled`, may leave the digest out: the check run then keeps its own.

Of `agent/migrations` it sends one thing only: the end of a check run a device's controller left unfinished, as
`neutral`, no verdict at all, so the hub's commit status of that name says alone what holds.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from typing import Any

from agent_hub.dfx_app import display
from agent_hub.pulls.derive import HUB_STATUS, LIGHT_STATUS

NAME_RE = re.compile(r"agent/[a-z0-9][a-z0-9_-]{0,39}")
"""`agent/ci` and `agent/<check>`, the name of a check as `.agent/ci.json` may give it (`automerge.rules.gate.NAME`)."""
MIGRATIONS = "agent/migrations"
OTHERS = frozenset({HUB_STATUS, LIGHT_STATUS, MIGRATIONS})
"""The names of that form another writer of the hub reports."""
CONCLUSIONS = frozenset({"success", "failure", "cancelled", "neutral"})
"""How the CI controller ends a check run. `neutral` says that the definition no longer names the check, so it is no
check of the head any more; the aggregate is one always, and never ends so (`refusal`)."""
AGGREGATE = "agent/ci"
DIGEST_RE = re.compile(r"[0-9a-f]{12}")
_KEYS = frozenset({"name", "status", "output"})
_CREATED = frozenset({"head_sha", "details_url", "external_id"})
_OPTIONAL = frozenset({"details_url", "external_id", "started_at", "completed_at", "conclusion"})


def reports(name: object) -> bool:
    """Whether the CI controller reports under `name`; the approval's name is refused beside it (`refusal`)."""
    return isinstance(name, str) and NAME_RE.fullmatch(name) is not None and name not in OTHERS


def refusal(method: str, body: Any, approval_names: Iterable[str]) -> str | None:
    """Why the provider does not send `body` for the CI controller (`provider.ScopedClient._check_named`), None for a
    check run it may report: `approval_forgery` for the name of the approval, `verdict_forgery` for every other name it
    does not report, `body_refused` for another form."""
    if not isinstance(body, Mapping) or not isinstance(body.get("name"), str):
        return "body_refused"
    name = body["name"]
    if name.strip().lower() in approval_names:
        return "approval_forgery"
    left = method == "PATCH" and (body.get("status"), body.get("conclusion")) == ("completed", "neutral")
    if not reports(name) and not (name == MIGRATIONS and left):
        return "verdict_forgery"
    created = method == "POST"
    required = _KEYS | _CREATED if created else _KEYS
    if not required <= set(body) <= required | _OPTIONAL or not display.form_holds(created, body):
        return "body_refused"
    conclusion, digest = body.get("conclusion"), body.get("external_id")
    if conclusion == "neutral" and name == AGGREGATE:
        return "body_refused"
    named = (
        conclusion == "cancelled" or name == MIGRATIONS if digest is None else DIGEST_RE.fullmatch(digest) is not None
    )
    return None if named and conclusion in (None, *CONCLUSIONS) else "body_refused"
