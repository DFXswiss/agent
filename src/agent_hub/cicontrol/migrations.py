"""The commit status `agent/migrations` of the open pull requests of the repositories whose checks the platform runs
(HOT-54): the migrations of the head fit the tip of the base.

The hub judges them itself when it builds the facts of the merge (`automerge.rules.migrations`), again whenever the base
moved. This job shows that stored judgement on the head and asks GitHub for nothing.

It writes only `success`. The judgement takes every other state of this status for the word of a device's controller and
never lifts it, so a refusal the hub wrote would hold the head for ever, also after the base moved. A head that does not
fit therefore gets no status, and one that no longer fits keeps the green one: the merge asks the judgement, which holds
the head beside a green status too, and the platform's page names it.

The status says what the kept facts say already, so it never makes them stale for a head that can be merged: the hub
stores it itself when GitHub accepted it (`agent_hub.pulls.ownresult`, "The status `agent/migrations`").

It stays a commit status, no check run: it is never `pending`, so it shows no yellow dot (ADR-4550). A write takes its
room from the budget all such writes of the hub share (`prflow.live`, "Pace")."""

from __future__ import annotations

import logging
from collections import OrderedDict
from typing import Any

from agent_hub.automerge.rules.migrations import MIGRATIONS
from agent_hub.cicontrol.statuses import OPERATION, ROLE
from agent_hub.coordinator import light
from agent_hub.db.pool import transaction
from agent_hub.dfx_app.provider import DfxAppError
from agent_hub.measuring.writer import Access, NotWritten
from agent_hub.prflow import live
from agent_hub.pulls import ownresult

LOG = logging.getLogger("agent_hub.cicontrol")
SUCCESS = "success"
FITS = "the migrations fit the base branch; the merge judges them again"
NONE = "no migration"
KEPT = 2000
_ROWS = (
    "SELECT r.org_id::text, r.full_name, p.number, p.head_sha, f.facts ->> 'migrations',"
    " f.facts ->> 'migration_files', f.facts ? 'migrations_unread', c.conclusion"
    " FROM hub.core_repo r JOIN hub.core_pull p ON p.repo_id = r.id AND p.state = 'open'"
    " JOIN hub.core_pull_facts f ON f.repo_id = p.repo_id AND f.number = p.number AND f.head_sha = p.head_sha"
    " LEFT JOIN hub.core_check c ON c.repo_id = p.repo_id AND c.head_sha = p.head_sha AND c.kind = 'status'"
    " AND c.name = %s"
    " WHERE r.full_name = ANY(%s::text[]) AND r.unlisted_at IS NULL AND r.coordinated ORDER BY r.id, p.number"
)


def wanted(judgement: str | None, files: str | None, unread: bool) -> str | None:
    """The text of the green status, None for a head that gets none."""
    if unread:
        return None
    if judgement == SUCCESS:
        return FITS
    return NONE if judgement == "missing" and files == "false" else None


class Writer(Access):
    def post(self, org: str, repo: str, sha: str, text: str, url: str) -> Any:
        """The status as GitHub's answer shows it."""
        client = self.client(org, repo, ROLE, OPERATION)
        sent = {"state": SUCCESS, "context": MIGRATIONS, "description": text, "target_url": url}
        answer = client.request("POST", f"/repos/{repo}/statuses/{sha}", json=sent)
        if answer.status != 201:
            raise NotWritten(f"status_http_{answer.status}")
        return answer.data


WRITER: list[Any] = [Writer()]
"""The job's writer (tests set a double)."""
_posted: OrderedDict[tuple[str, str], None] = OrderedDict()
"""The commits this process posted on: the hub's record of it comes with GitHub's next delivery."""


def run(context: Any) -> int:
    """One pass; the number of statuses written."""
    with transaction(context.pool) as connection:
        rows = connection.execute(_ROWS, (MIGRATIONS, list(light.PLATFORM))).fetchall()
    count, now, budget = 0, context.clock(), live.PACE[0]
    for org, repo, number, sha, judgement, files, unread, shown in rows:
        text = wanted(judgement, files, unread)
        if text is None or shown is not None or (repo, sha) in _posted:
            continue
        if not budget.room(now, live.STATUS_KEEP):
            break  # the next pass goes on
        budget.spend(1)
        try:
            url = f"{context.config.public.origin}/github/{repo}/pull/{number}"
            answer = WRITER[0].post(org, repo, sha, text, url)
        except (NotWritten, DfxAppError) as error:
            LOG.warning("cicontrol.migrations repo=%s number=%s not_written=%s", repo, number, error.code)
            continue
        _posted[repo, sha] = None
        while len(_posted) > KEPT:
            _posted.popitem(last=False)
        if isinstance(answer, dict):  # the answer names no commit, a delivery does
            ownresult.accepted(context.pool, context.clock, repo, "status", {**answer, "sha": sha}, known=True)
        count += 1
    return count
