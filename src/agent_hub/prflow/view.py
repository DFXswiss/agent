"""The read-only view of the hub's pull request orchestration (ADR-1661): `GET /v1/orgs/{org}/pr-intents`.

An organization's newest `SHOWN` recorded intents (`hub.core_pull_intent`), newest first, each with its repository as
`owner/name` (`hub.core_repo`) and the outcome of its run (`hub.core_pull_intent_run`), if it has one, so the shadow's
evidence is visible through the Agent API before any live write.

- `outcome` is the run's outcome (`done`, `stale`, `failed`, `refused:<code>`), `claimed` while the run has only its
  claim, and null for an intent that never ran - every `shadow` one, since nothing carries it out.
- `detail` holds only the planner's codes of `DETAIL_KEYS` whose values are codes (`CODE`); any other key or value is
  left out, so the answer stays metadata only (KONZEPT E-67) whatever a later planner records.
- `summary` counts the returned intents per kind and per mode; `cut` is true when older intents were left out (they
  stay, E-66).

One statement after the right's check (ADR-1191 section 3): the organization's newest `SHOWN + 1` intents along the
index `core_pull_intent_org_recorded (org_id, recorded_at DESC, id DESC)`, each with its repository's name (a probe of
`hub.core_repo`, a handful of rows) and its run through `core_pull_intent_run_key (org_id, key, outcome)`, at most two
rows per key. The statement is never prepared (`read`): a generic plan, which does not know the organization, may walk
`core_pull_intent_recorded (recorded_at, org_id, key)` across every other organization's newer intents (measured in
`tests/platform/hub/merging/test_pr_intents_timing.py`).
"""

from __future__ import annotations

import re
from collections import Counter
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.crypto.encoding import format_time
from agent_hub.orgs import rights

Connection = psycopg.Connection[Any]
SHOWN = 200
"""The most intents one answer holds, the newest."""
DETAIL_KEYS = ("cycle", "description", "needs_person", "reason", "route")
"""The keys of an intent's detail the planner records (`agent_hub.prflow.plan`), each a code."""
CODE = re.compile(r"[a-z0-9_]+([:,.-][a-z0-9_]+)*")
"""A code of the planner (`held:review_hold,stale`, `release_develop_to_main`, `3`), never a text."""
CODE_MAX = 128
"""The longest code the answer carries."""
LIST = (
    "SELECT i.id, (SELECT r.full_name FROM hub.core_repo r WHERE r.id = i.repo_id AND r.org_id = i.org_id),"
    " i.number, i.head_sha, i.kind, i.mode, i.detail, i.recorded_at, x.outcome"
    " FROM (SELECT id, org_id, repo_id, number, head_sha, kind, key, mode, detail, recorded_at"
    "   FROM hub.core_pull_intent WHERE org_id = %(org)s ORDER BY recorded_at DESC, id DESC LIMIT %(limit)s) i"
    " LEFT JOIN LATERAL (SELECT y.outcome FROM hub.core_pull_intent_run y WHERE y.org_id = i.org_id AND y.key = i.key"
    "   ORDER BY y.outcome = 'claimed', y.ran_at DESC LIMIT 1) x ON true"
    " ORDER BY i.recorded_at DESC, i.id DESC"
)
"""The organization's newest intents with their repositories and run outcomes (module docstring); a run's outcome is
preferred to its claim."""


def _detail(raw: Any) -> dict[str, str]:
    """The codes of `DETAIL_KEYS` in `raw` (module docstring)."""
    if not isinstance(raw, dict):
        return {}
    found: dict[str, str] = {}
    for key in DETAIL_KEYS:
        value = raw.get(key)
        if isinstance(value, str) and len(value) <= CODE_MAX and CODE.fullmatch(value):
            found[key] = value
    return found


def _view(row: tuple[Any, ...]) -> dict[str, Any]:
    ident, repo, number, head_sha, kind, mode, detail, recorded_at, outcome = row
    return {
        "id": str(ident),
        "repo": None if repo is None else str(repo),
        "number": int(number),
        "head_sha": str(head_sha),
        "kind": str(kind),
        "mode": str(mode),
        "detail": _detail(detail),
        "recorded_at": format_time(recorded_at),
        "outcome": None if outcome is None else str(outcome),
    }


def read(connection: Connection, org: UUID) -> list[tuple[Any, ...]]:
    """The rows of `LIST` for `org`, at most `SHOWN + 1`. Never prepared (`prepare=False`): psycopg sends the statement
    unnamed, which PostgreSQL always plans with the organization's value, so it walks `core_pull_intent_org_recorded`
    and never takes a generic plan, which may walk `core_pull_intent_recorded` across other organizations' newer
    intents (module docstring)."""
    return connection.execute(LIST, {"org": org, "limit": SHOWN + 1}, prepare=False).fetchall()


def list_intents(connection: Connection, user: UUID, org: UUID) -> dict[str, Any]:
    """`GET /v1/orgs/{org}/pr-intents` (`org:member`; module docstring); `404 not_found` for a non-member."""
    rights.require(connection, user, rights.ORG_MEMBER, org_id=org)
    rows = read(connection, org)
    intents = [_view(row) for row in rows[:SHOWN]]
    kinds = Counter(intent["kind"] for intent in intents)
    modes = Counter(intent["mode"] for intent in intents)
    return {
        "intents": intents,
        "summary": {"kinds": dict(sorted(kinds.items())), "modes": dict(sorted(modes.items()))},
        "cut": len(rows) > SHOWN,
    }
