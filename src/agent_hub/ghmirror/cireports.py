"""What the CI controller of a device reported on a commit, as the hub's mirror of GitHub holds it (ADR-4550, KONZEPT
E-93): the App's check runs `agent/<check>`, `agent/ci` and `agent/migrations`, and its commit statuses of these names.

The controller asks where its own file cannot tell: after a creation whose answer never came, after a lost file, and
for the statuses that stand beside its check runs (`agent_runner.ci.github`). It never asks GitHub.

`GET /v1/device/github-mirror/{owner}/{name}/ci-reports?head_sha=<sha>` answers in one statement, so in one snapshot:

- `kept` false: the hub does not mirror the checks of the repository, reads it only for the overview (`coordinated`
  false), or it is none of an organization whose workgroups the device is assigned to. The controller goes by its own
  file then.
- `kept` true: `check_runs` (`id`, `name`, `status`, `conclusion` and `as_of`, GitHub's time of that fact), newest first
  and at most `RUNS_MAX`, and the newest state of each context (`statuses`), at most `STATUSES_MAX`. Only what the App
  itself wrote: a check run by the App's ID, a status by its account. What is named here GitHub has.
- `current`: whether what is **not** named is missing at GitHub as well. The mirror cannot say that by itself, since a
  delivery may be under way or lost. So it is true only while all of this holds: the projector took every event of the
  checks and is not behind (`ci.LAG_SECONDS`), no rebuild runs, no open reason names the commit, the delivery ledger was
  compared with GitHub's own list within `COMPARED`, it names no lost delivery of `EVENTS` of the last `LOST_WITHIN`,
  and both lists are whole. The controller also waits for the delivery of its creation before it relies on it
  (`agent_runner.ci.github.SETTLED_S`)."""

from __future__ import annotations

import re
from collections.abc import Sequence
from datetime import datetime, timedelta
from typing import Any

import psycopg

from agent_hub.crypto.encoding import format_time
from agent_hub.dfx_app import ci_checks, display
from agent_hub.ghmirror import ci, losses

MIGRATIONS, APPROVAL = "agent/migrations", "agent/approval"
RUNS_MAX = 200
"""The check runs of one answer: the 21 names of a full definition with about ten each. One takes at most 190 bytes and
a status 90, so the answer fits the runner's socket line of 65536 bytes."""
STATUSES_READ, STATUSES_MAX = 300, 100
"""The statuses read, of which the newest of each context is answered: `agent/ci` alone may have one per check."""
EVENTS = ("check_run", "status")
COMPARED = timedelta(seconds=90)
"""How old the ledger's last comparison may be (`agent_hub.deliveryledger.ledger.COMPARED_SECONDS`)."""
LOST_WITHIN = timedelta(hours=1)
"""How far back a lost delivery counts: longer than the controller waits before it relies on `current`."""
SHA_RE = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")
READ = (
    "SELECT COALESCE(p.replay_until IS NULL AND NOT p.clearing AND p.rebuild_requested_at IS NULL"
    " AND p.checks_through = p.seq AND p.checks_since = 0, false)"
    " AND COALESCE((SELECT w.received_at FROM hub.github_delivery_raw w WHERE w.seq > p.seq ORDER BY w.seq LIMIT 1)"
    " >= %(late)s, true)"
    " AND NOT EXISTS (SELECT 1 FROM hub.gh_sync_reason s WHERE s.repository_id = g.id AND s.head_sha = %(sha)s"
    " AND s.head_sha IS NOT NULL AND (s.closed_at IS NULL OR s.kind = 'delivery')"
    " AND (s.owner = g.owner OR s.owner IS NULL))"
    f" AND COALESCE({losses.COMPARED} >= %(compared)s, false)"
    " AND NOT EXISTS (SELECT 1 FROM unnest(%(events)s::text[]) e (event) WHERE "
    + losses.newest("g.id", "e.event")
    + " >= %(lost)s),"
    " (SELECT jsonb_agg(jsonb_build_array(f.id, f.name, f.status, f.conclusion, f.as_of) ORDER BY f.id DESC) FROM"
    " (SELECT c.id, c.name, c.status, c.conclusion, c.as_of FROM hub.gh_check_run c"
    " WHERE c.repository_id = g.id AND c.head_sha = %(sha)s AND c.owner = g.owner AND c.app_id = %(app)s"
    " ORDER BY c.id DESC LIMIT %(runs)s) f),"
    " (SELECT jsonb_agg(jsonb_build_array(f.context, f.state) ORDER BY f.id DESC) FROM (SELECT t.id, t.context,"
    " t.state FROM hub.gh_status t WHERE t.repository_id = g.id AND t.sha = %(sha)s AND t.owner = g.owner"
    " AND t.creator_login = %(login)s ORDER BY t.id DESC LIMIT %(statuses)s) f)"
    " FROM hub.core_repo r JOIN hub.gh_repo g ON g.full_name = r.full_name AND g.owner = %(owner)s AND NOT g.deleted"
    " CROSS JOIN hub.gh_position p"
    " WHERE r.full_name = %(repo)s AND r.org_id = ANY(%(orgs)s::uuid[]) AND r.unlisted_at IS NULL"
    " AND r.coordinated AND p.name = 'projector' ORDER BY g.as_of DESC LIMIT 1"
)
"""Whether the mirror is current for the commit, the App's check runs and its statuses there, by the indexes
`gh_check_run_head`, `gh_status_sha`, `gh_sync_reason_head` and `gh_delivery_gap_lost`."""
STATEMENTS = (READ,)
"""`tests/platform/hub/contexts/test_mirror_ci_reports_timing.py` times it."""


def reported(name: object) -> bool:
    """Whether the CI controller of a device reports under `name`: as the hub's own (`ci_checks.reports`), and
    `agent/migrations`, which that one writes in the form of its other reports."""
    return name == MIGRATIONS or (ci_checks.reports(name) and name != APPROVAL)


def answer(
    connection: psycopg.Connection[Any], repo: str, sha: str, orgs: Sequence[str], now: datetime, *, enabled: bool
) -> dict[str, Any]:
    """The answer of the route (module docstring); `repo` in lower case, `orgs` the organizations the device is assigned
    to a workgroup of."""
    if not enabled or not orgs:
        return {"kept": False}
    app_id, slug = display.app()
    asked = {
        "repo": repo,
        "owner": repo.split("/", 1)[0],
        "orgs": list(orgs),
        "sha": sha,
        "app": app_id,
        "login": f"{slug}[bot]",
        "events": list(EVENTS),
        "late": now - timedelta(seconds=ci.LAG_SECONDS),
        "compared": now - COMPARED,
        "lost": now - LOST_WITHIN,
        "runs": RUNS_MAX + 1,
        "statuses": STATUSES_READ + 1,
    }
    row = connection.execute(READ, asked).fetchone()
    if row is None:
        return {"kept": False}
    current, runs, statuses = bool(row[0]), list(row[1] or []), list(row[2] or [])
    newest: dict[str, str] = {}
    for context, state in statuses[:STATUSES_READ]:  # newest first
        if reported(context):
            newest.setdefault(context, state)
    whole = len(runs) <= RUNS_MAX and len(statuses) <= STATUSES_READ and len(newest) <= STATUSES_MAX
    return {
        "kept": True,
        "current": current and whole,
        "check_runs": [
            {
                "id": number,
                "name": name,
                "status": status,
                "conclusion": conclusion,
                "as_of": format_time(datetime.fromisoformat(as_of)),
            }
            for number, name, status, conclusion, as_of in runs[:RUNS_MAX]
            if reported(name)
        ],
        "statuses": [{"context": context, "state": state} for context, state in list(newest.items())[:STATUSES_MAX]],
    }
