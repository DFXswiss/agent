"""The entries of a head that only show something, as a client may leave them out of its checks (ADR-3794 point 4).

GitHub's command line lists the checks of a pull request without the App that wrote each, so a client cannot tell a
display of the hub from a check of another App. `of_head` tells it from the mirror: the check runs of the App
`dfx-agent` that the rule of `agent_hub.dfx_app.display` names as displays, of each name only the newest one, since
GitHub shows a client no older one. Each comes with GitHub's ID, its state, its conclusion and GitHub's time of it (the
end of a check run that ended, else its start): the command line prints no ID, so a client knows an entry by these and
takes one it cannot match for a check. The mirror's `as_of` may be a time that stands in for a missing one
(`agent_hub.ghmirror.checks`), so the delivery that wrote the row says whether GitHub sent it (`SENT`); a display of
which GitHub sent no such time is not named and so counts as a check. `stored_at` is when the hub got the delivery that
says so and `read_at` when it answers, both by the hub's clock: from the two a client knows whether GitHub showed the
display before the client read its list.

A name that any other check of the head carries as well is left out, whoever wrote it and in whatever case: the client
sees only names. A commit status is never a display: a context shows only its newest status, whoever posted it.

The answer is None, never an empty list, while the mirror cannot say it for the whole head: it is rebuilt or behind, it
does not hold the repository, a delivery of the commit is unsettled, or the commit has more than `MAX_ROWS` runs or
statuses. A client then takes every entry for a check.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping, Sequence
from datetime import datetime, timedelta
from typing import Any

from agent_hub.crypto.encoding import format_time
from agent_hub.dfx_app import display
from agent_hub.ghmirror import checks as deliveries
from agent_hub.ghmirror import ci
from agent_hub.pulls import derive

MAX_ROWS = ci.MAX_ROWS
"""The check runs, and the statuses, of one commit read at most: beyond it `ci` calls the commit `unknown` as well."""
NAMED = 50
"""The displays of one commit named at most, the newest ones; a client takes any other for a check."""
SENT_BYTES = 64 * 1024
"""The largest delivery read for the time GitHub sent; a display of a larger one is not named."""
HEAD = (
    "SELECT p.replay_until IS NOT NULL OR p.clearing OR p.rebuild_requested_at IS NOT NULL"
    "   OR p.checks_through IS DISTINCT FROM p.seq OR p.checks_since IS DISTINCT FROM 0,"
    " (SELECT r.received_at FROM hub.github_delivery_raw r WHERE r.seq > p.seq ORDER BY r.seq LIMIT 1),"
    " m.id IS NULL OR EXISTS (SELECT 1 FROM hub.gh_sync_reason s WHERE s.repository_id = m.id"
    "   AND s.head_sha = %(sha)s AND s.head_sha IS NOT NULL AND (s.closed_at IS NULL OR s.kind = 'delivery')"
    "   AND (s.owner = m.owner OR s.owner IS NULL)),"
    " (SELECT COALESCE(jsonb_agg(jsonb_build_array(c.id, c.app_id, c.app_slug, c.name, c.as_of, c.status,"
    "   c.conclusion, c.written_at, c.seq)), '[]'::jsonb)"
    "   FROM (SELECT * FROM hub.gh_check_run x WHERE x.repository_id = m.id AND x.head_sha = %(sha)s"
    "     AND x.owner = m.owner ORDER BY x.id DESC LIMIT %(limit)s) c),"
    " (SELECT COALESCE(jsonb_agg(t.context), '[]'::jsonb)"
    "   FROM (SELECT * FROM hub.gh_status x WHERE x.repository_id = m.id AND x.sha = %(sha)s"
    "     AND x.owner = m.owner ORDER BY x.id DESC LIMIT %(limit)s) t)"
    " FROM hub.gh_position p LEFT JOIN LATERAL (SELECT g.id, g.owner FROM hub.gh_repo g WHERE g.full_name = %(name)s"
    "   AND g.owner = split_part(%(name)s, '/', 1) ORDER BY g.as_of DESC LIMIT 1) m ON true"
    " WHERE p.name = 'projector'"
)
"""Whether the mirror is current and settled for the commit (`ci.POSITION`, `ci.UNHELD`), its check runs
(`gh_check_run_head`) and the names of its statuses (`gh_status_sha`), all in the one snapshot of the statement."""
SENT = (
    "SELECT w.seq, w.body FROM hub.github_delivery_raw w WHERE w.seq = ANY(%(seqs)s) AND w.event = 'check_run'"
    " AND w.size <= %(size)s"
)
"""The deliveries that wrote the rows of the displays, by the primary key; no delivery is ever changed or deleted."""


def _key(name: object) -> str:
    """The name as two entries share it: a client must not take one for the other because of a letter's case."""
    return str(name).strip().casefold()


def _sent(connection: Any, runs: Iterable[Sequence[Any]]) -> dict[int, datetime]:
    """The end or the start GitHub itself sent, by the delivery that wrote the row; without one it is missing."""
    seqs = [int(run[8]) for run in runs if run[8] is not None]
    if not seqs:
        return {}
    rows = connection.execute(SENT, {"seqs": seqs, "size": SENT_BYTES}).fetchall()
    found = {int(seq): deliveries.sent_time(json.loads(bytes(body))) for seq, body in rows}
    return {seq: at for seq, at in found.items() if at is not None}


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
    shown = [run for run in runs if display.shown(run[1], run[2], str(run[3]))]
    taken = {_key(name) for name in statuses}
    taken |= {_key(run[3]) for run in runs if not display.shown(run[1], run[2], str(run[3]))}
    taken |= {_key(check["name"]) for check in checks if derive.counts_as_check(check["kind"], check["name"])}
    newest = {_key(run[3]): run for run in sorted(shown, key=lambda run: int(run[0]))}
    named = [run for key, run in newest.items() if key not in taken]
    named = sorted(named, key=lambda run: -int(run[0]))[:NAMED]
    sent = _sent(connection, named)
    entries = [
        {
            "kind": "check_run",
            "name": str(name),
            "github_id": int(ident),
            "status": str(status),
            "conclusion": conclusion,
            "at": format_time(datetime.fromisoformat(at)),
            "stored_at": format_time(datetime.fromisoformat(stored)),
        }
        for ident, _, _, name, at, status, conclusion, stored, seq in named
        if sent.get(seq) == datetime.fromisoformat(at)
    ]
    return {"app_id": display.app()[0], "read_at": format_time(now), "entries": entries}
