"""The entries of a head that only show something, as a client may leave them out of its checks (ADR-3794 point 4).

GitHub's command line lists the checks of a pull request without the App that wrote each, so a client cannot tell a
display of the hub from a check of another App. `of_head` tells it from the mirror: the check runs of the App
`dfx-agent` that the rule of `agent_hub.dfx_app.display` names as displays, and the commit status `agent/light-checks`
of a head from before ADR-3794, which the App's own account posted. Each comes with GitHub's ID and time (the end of a
check run that ended, else its start; the time of a status): the command line prints no ID, so a client knows an entry
by its kind, its name and that time, and takes one it cannot match for a check.

A name that any other check of the head carries as well is left out, whoever wrote it: the client sees only names.

The answer is None, never an empty list, while the mirror cannot say it for the whole head: it is rebuilt or behind, it
does not hold the repository, a delivery of the commit is unsettled, or the commit has more than `MAX_ROWS` runs or
statuses. A client then takes every entry for a check.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from datetime import datetime, timedelta
from typing import Any

from agent_hub.crypto.encoding import format_time
from agent_hub.dfx_app import display
from agent_hub.ghmirror import ci
from agent_hub.pulls import derive

MAX_ROWS = 2 * ci.MAX_ROWS
"""The check runs, and the statuses, of one commit read at most: as many checks as `ci` judges and as many displays."""
HEAD = (
    "SELECT p.replay_until IS NOT NULL OR p.clearing OR p.rebuild_requested_at IS NOT NULL"
    "   OR p.checks_through IS DISTINCT FROM p.seq OR p.checks_since IS DISTINCT FROM 0,"
    " (SELECT r.received_at FROM hub.github_delivery_raw r WHERE r.seq > p.seq ORDER BY r.seq LIMIT 1),"
    " m.id IS NULL OR EXISTS (SELECT 1 FROM hub.gh_sync_reason s WHERE s.repository_id = m.id"
    "   AND s.head_sha = %(sha)s AND s.head_sha IS NOT NULL AND (s.closed_at IS NULL OR s.kind = 'delivery')"
    "   AND (s.owner = m.owner OR s.owner IS NULL)),"
    " (SELECT COALESCE(jsonb_agg(jsonb_build_array(c.id, c.app_id, c.app_slug, c.name, c.as_of)), '[]'::jsonb)"
    "   FROM (SELECT * FROM hub.gh_check_run x WHERE x.repository_id = m.id AND x.head_sha = %(sha)s"
    "     AND x.owner = m.owner ORDER BY x.id DESC LIMIT %(limit)s) c),"
    " (SELECT COALESCE(jsonb_agg(jsonb_build_array(t.id, t.creator_login, t.context, t.as_of)), '[]'::jsonb)"
    "   FROM (SELECT * FROM hub.gh_status x WHERE x.repository_id = m.id AND x.sha = %(sha)s"
    "     AND x.owner = m.owner ORDER BY x.id DESC LIMIT %(limit)s) t)"
    " FROM hub.gh_position p LEFT JOIN LATERAL (SELECT g.id, g.owner FROM hub.gh_repo g WHERE g.full_name = %(name)s"
    "   AND g.owner = split_part(%(name)s, '/', 1) ORDER BY g.as_of DESC LIMIT 1) m ON true"
    " WHERE p.name = 'projector'"
)
"""Whether the mirror is current and settled for the commit (`ci.POSITION`, `ci.UNHELD`), its check runs
(`gh_check_run_head`) and its statuses (`gh_status_sha`), all in the one snapshot of the statement."""


def of_head(
    connection: Any, full_name: str, head_sha: str, checks: Iterable[Mapping[str, Any]], now: datetime
) -> dict[str, Any] | None:
    """The displays of the head (module docstring); `checks` are the stored checks of the same head, whose names no
    display takes."""
    row = connection.execute(HEAD, {"name": full_name, "sha": head_sha, "limit": MAX_ROWS + 1}).fetchone()
    if row is None:
        return None
    stale, waiting, unsettled, runs, statuses = row
    behind = waiting is not None and now - waiting > timedelta(seconds=ci.LAG_SECONDS)
    if stale or unsettled or behind or max(len(runs), len(statuses)) > MAX_ROWS:
        return None
    app_id, slug = display.app()
    found = [
        ("check_run", int(ident), str(name), at, display.shown(app, by, name)) for ident, app, by, name, at in runs
    ]
    found += [
        ("status", int(ident), str(name), at, name == derive.LIGHT_STATUS and str(login).lower() == f"{slug}[bot]")
        for ident, login, name, at in statuses
    ]
    taken = {name for _, _, name, _, shown in found if not shown}
    taken |= {str(check["name"]) for check in checks if derive.counts_as_check(check["kind"], check["name"])}
    entries = [
        {"kind": kind, "name": name, "github_id": ident, "at": format_time(datetime.fromisoformat(at))}
        for kind, ident, name, at, shown in found
        if shown and name not in taken
    ]
    return {"app_id": app_id, "entries": entries}
