"""What the pages offer a person of ADR-3726, stored before a page asks (E-101): the job `personacts.offers`.

Every `INTERVAL_SECONDS` it works out, for every kind of person at once (`rights.KINDS`), what holds each act:

- **Of a pull request** (`keep`, `hub.core_pull_acts`): each act of `store.PULL_ACTS` with its conditions and one
  refusal per kind of person. Every open pull request, each whose state or head moved or whose author became known
  since its answer, and those without an answer yet.
- **Of a release** (`keep_release`, `hub.release_own`): the person's own act on a release pull request
  (`release.offer`), for each workgroup with a live deploy target. Every open one, one that changed within `RECENT` or
  whose release text in the workgroup expired within it or is still valid, one whose stored offer names
  `request_ordered`, one whose stored offer names `facts_missing` once the mirror names its merge commit, and those
  without an answer yet.

The requests only select the stored answer of the asking person's kind (`store.of_page`, `release.offered`), and only
while it is one for the present head: the checks of a head say nothing about the next one. They decide
nothing with it: an order and the write are judged again from the tables themselves, each in its own transaction, so an
answer that is a few seconds old never lets anything through.

A pass goes in pages of `PAGE`, each in a transaction of its own (ADR-1191 section 3) that reads one snapshot
(`db.snapshot`), so an answer never mixes the facts of two heads. It writes a row only when its answer changed. A page
that fails waits for the next pass and holds back no other; a lost connection ends the pass.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Sequence
from datetime import datetime, timedelta
from typing import Any, LiteralString
from uuid import UUID

import psycopg
from psycopg.types.json import Jsonb

from agent_hub import features
from agent_hub.db import snapshot
from agent_hub.db.pool import transaction
from agent_hub.deploy import targets as deploy_targets
from agent_hub.personacts import release, store
from agent_hub.release import exception, overview
from agent_hub.release.text import BRANCH, HEAD_BRANCH, REPO

Connection = psycopg.Connection[Any]
LOG = logging.getLogger("agent_hub.personacts")
INTERVAL_SECONDS = 5.0
PAGE = 50
BACKLOG = 500
"""At most this many pull requests without an answer per pass, the newest first."""
RELEASES = 50
"""At most this many ended releases without an answer per pass, the newest first; every live one is in each pass."""
RECENT = timedelta(days=2)
"""A release text is valid for 24 hours, so nothing changes any more for a release that ended longer ago and whose
every release request expired longer ago (`_TEXT_RECENT`): a text issued a day after the merge may order its rollout,
and the offer changes when that text expires (`release._ORDERED`)."""
OPEN: LiteralString = "SELECT id FROM hub.core_pull WHERE state = 'open' ORDER BY id"
ENDED: LiteralString = (
    "SELECT p.id FROM hub.core_pull_acts a JOIN hub.core_pull p ON p.id = a.pull_id"
    " JOIN hub.core_repo r ON r.id = p.repo_id AND r.unlisted_at IS NULL AND r.coordinated"
    " WHERE p.state <> 'open' AND (a.state <> p.state OR a.head_sha <> p.head_sha OR (a.author_id IS NULL"
    " AND EXISTS (SELECT FROM hub.gh_pull g WHERE g.repository_id = r.github_id AND g.number = p.number"
    " AND g.owner = split_part(r.full_name, '/', 1) AND g.author_id IS NOT NULL))) ORDER BY p.id"
)
MISSING: LiteralString = (
    "SELECT p.id FROM hub.core_pull p JOIN hub.core_repo r ON r.id = p.repo_id AND r.unlisted_at IS NULL"
    " AND r.coordinated WHERE p.state <> 'open' AND NOT EXISTS"
    " (SELECT FROM hub.core_pull_acts a WHERE a.pull_id = p.id) ORDER BY p.id DESC LIMIT %s"
)
KEEP: LiteralString = (
    "INSERT INTO hub.core_pull_acts AS k (pull_id, org_id, state, head_sha, author_id, acts, changed_at)"
    " SELECT p.id, p.org_id, v.value ->> 'state', v.value ->> 'head',"
    " (v.value ->> 'author')::bigint, v.value -> 'acts', %(now)s"
    " FROM jsonb_each(%(rows)s) AS v JOIN hub.core_pull p ON p.id = v.key::uuid ORDER BY p.id"
    " ON CONFLICT (pull_id) DO UPDATE SET state = EXCLUDED.state, head_sha = EXCLUDED.head_sha,"
    " author_id = EXCLUDED.author_id, acts = EXCLUDED.acts, changed_at = EXCLUDED.changed_at"
    " WHERE (k.state, k.head_sha, k.author_id, k.acts)"
    " IS DISTINCT FROM (EXCLUDED.state, EXCLUDED.head_sha, EXCLUDED.author_id, EXCLUDED.acts)"
)
TARGET_LIVE = deploy_targets.live("t")
"""The deploy target `t` is neither retired nor ended with the agent that registered it (ADR-5312 section 3): the rule
of every reader of a target, so a workgroup whose targets all ended gets no offer."""
_RELEASE: LiteralString = (
    "SELECT r.org_id, w.wg_id, p.number FROM hub.core_repo r"
    " JOIN hub.core_pull p ON p.repo_id = r.id AND p.base = %(base)s AND p.head = %(head)s"
    f" JOIN (SELECT DISTINCT t.org_id, t.wg_id FROM hub.deploy_target t WHERE {TARGET_LIVE}) w"
    " ON w.org_id = r.org_id LEFT JOIN hub.release_own o ON o.wg_id = w.wg_id AND o.number = p.number"
    " WHERE r.full_name = %(repo)s AND r.unlisted_at IS NULL AND r.coordinated"
)
_TEXT_RECENT: LiteralString = (
    "EXISTS (SELECT FROM hub.release_request q WHERE q.wg_id = w.wg_id AND q.number = p.number"
    " AND q.not_after >= %(recent)s)"
)
"""A release request of the workgroup for the pull request whose text expired within `RECENT` or is still valid: the
offer of a merged release turns from `request_ordered` back to the rollout once that text expired, however long ago
GitHub's row of the pull request last changed (Review 2 of #4464). The index `release_request_number` (wg_id, number),
a handful of rows per release."""
_ORDERED_KEPT: LiteralString = "o.offer -> 'refusals' ->> 'granted' = 'request_ordered'"
"""The stored offer names `request_ordered` (`release.offer`): a refusal that ends for certain, once every text that
ordered the rollout expired (`release._ORDERED`), so the release stays due until the job worked that out. The row of
`hub.release_own` by its primary key, which `_RELEASE` joins already."""
_MISSING_KEPT: LiteralString = (
    "(o.offer -> 'refusals' ->> 'granted' = 'facts_missing' AND EXISTS (SELECT FROM hub.gh_pull g"
    " WHERE g.repository_id = r.github_id AND g.number = p.number AND g.owner = split_part(r.full_name, '/', 1)"
    " AND g.merged AND g.head_sha = p.head_sha AND g.merge_sha IS NOT NULL))"
)
"""The stored offer names `facts_missing` (`release.merged_as`: GitHub merged the release, but the mirror of its
deliveries named no merge commit of the head), and the mirror names that commit now, as `release._MERGED` reads it:
the delivery that names it changes no row `LIVE` reads otherwise, so the release is due until the job worked it out
with that commit (follow-up of #4837, point 7). While the mirror names none - a release merged before its deliveries
were stored may never get one - this clause does not make it due: before the follow-up of #4907 (point 3), each such
release was worked out again in every workgroup in every pass. An open release stores `facts_missing` as well, while
its facts are not fresh or its draft cannot be marked ready (`release.conditions`, `release.offer`); one that closes
unmerged, without a recent text, while the job stands still for longer than `RECENT` is then read by no clause and
keeps `facts_missing` instead of `not_merged`, a refusal of the rollout all the same. The same row of
`hub.release_own`, and the mirror's row by its unique key (repository, number, owner)."""
LIVE: LiteralString = (
    f"{_RELEASE} AND (p.state = 'open' OR p.updated_at >= %(recent)s OR {_TEXT_RECENT} OR {_ORDERED_KEPT}"
    f" OR {_MISSING_KEPT})"
    " ORDER BY p.state = 'open' DESC, p.number DESC, w.wg_id"
)
"""The releases an answer may still change for, in every workgroup: never cut, or the ones behind the cut would
never get theirs. Before, a merged release left them two days after GitHub's row last changed, also while a text that
ordered its rollout was still valid, and its page named `request_ordered` for ever after that text expired. And an
offer kept as `request_ordered` whose texts all expired more than `RECENT` ago - stored before that change, or while
the job stood still that long - was in neither `LIVE` nor `UNANSWERED` and stayed for ever (`_ORDERED_KEPT`, follow-up
of #4614 and #4730, point 2), and so did one kept as `facts_missing` whose merge commit the mirror named only after
that (`_MISSING_KEPT`, follow-up of #4837, point 7). A release whose merge commit the mirror never names is read here
only by the other clauses, never for its stored `facts_missing` alone."""
UNANSWERED: LiteralString = (
    f"{_RELEASE} AND p.state <> 'open' AND p.updated_at < %(recent)s AND NOT {_TEXT_RECENT} AND o.wg_id IS NULL"
    " ORDER BY p.number DESC, w.wg_id LIMIT %(limit)s"
)
KEEP_RELEASE: LiteralString = (
    "INSERT INTO hub.release_own AS k (wg_id, number, org_id, offer, changed_at) VALUES (%(wg)s, %(number)s, %(org)s,"
    " %(offer)s, %(now)s) ON CONFLICT (wg_id, number) DO UPDATE SET offer = EXCLUDED.offer,"
    " changed_at = EXCLUDED.changed_at WHERE k.offer IS DISTINCT FROM EXCLUDED.offer"
)


def keep(connection: Connection, ids: Sequence[UUID], now: datetime, *, records: bool) -> int:
    """Work out and store the answers of the pull requests `ids`; how many changed. `records` is the switch
    `records_decide` (`pulls.review_source`)."""
    rows = {
        str(ident): {
            "state": found.state,
            "head": found.head_sha,
            "author": found.author,
            "acts": store.offers(found, repo),
        }
        for ident, repo, found in store.pulls(connection, ids, records=records)
    }
    return connection.execute(KEEP, {"rows": Jsonb(rows), "now": now}).rowcount


def keep_release(connection: Connection, org: UUID, wg: UUID, number: int, now: datetime) -> int:
    """Work out and store what a person may do with the release pull request `number` in `wg`; 1 when it changed."""
    shown = overview.shown_of(connection, org, number, now)
    found = exception.read(connection, org, number, now, wg)
    offer = release.offer(connection, org, number, shown, found, wg=wg, now=now)
    named = {"wg": wg, "number": number, "org": org, "offer": Jsonb(offer), "now": now}
    return connection.execute(KEEP_RELEASE, named).rowcount


def _step(context: Any, work: Callable[..., int], *asked: Any, **named: Any) -> int:
    """One step in a transaction of its own (module docstring)."""
    try:
        return snapshot.read(context.pool, lambda connection: work(connection, *asked, **named))
    except Exception as error:
        if isinstance(error, psycopg.OperationalError) and (error.sqlstate or "08").startswith(("08", "57P")):
            raise  # the database is gone: the next pass tries again
        LOG.exception("personacts.offers failed for one page")
        return 0


def run_job(context: Any) -> int:
    """One pass of the job (module docstring); the number of answers that changed."""
    records, now = context.config.features.enabled(features.RECORDS_DECIDE), context.clock()
    asked = {"base": BRANCH, "head": HEAD_BRANCH, "repo": REPO, "recent": now - RECENT, "limit": RELEASES}
    with transaction(context.pool) as connection:
        ids = [row[0] for row in connection.execute(OPEN).fetchall()]
        ids += [row[0] for row in connection.execute(ENDED).fetchall()]
        ids += [row[0] for row in connection.execute(MISSING, (BACKLOG,)).fetchall()]
        due = [row for select in (LIVE, UNANSWERED) for row in connection.execute(select, asked).fetchall()]
    changed = 0
    for start in range(0, len(ids), PAGE):
        changed += _step(context, keep, ids[start : start + PAGE], now, records=records)
    for org, wg, number in due:
        changed += _step(context, keep_release, org, wg, int(number), now)
    return changed
