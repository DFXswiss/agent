"""The hub writes Ready itself (WP-29b, item RG-01 of ADR-1932): the `ready` and `draft_hold` intents of the mode `hub`.

A runner decides nothing about Ready and writes no Ready (the owner's rule of 2026-12-21, ADR-1932). Two paths record
a `ready` intent of the mode `hub` (`readying.MODE`) in `hub.core_pull_intent`, each after the hub decided it from its
own facts of exactly the head:

- a session's `github.update_pull_request` with `draft` false, accepted by check H3e of the registration
  (`agent_hub.operations.readying`, detail `origin` `session`);
- auto-merge's Ready of a finished draft (`agent_hub.automerge.store`, "Ready"; detail `origin` `auto_merge`), which
  ordered a device before.

A `draft_hold` intent of the mode `hub` is the compensation of a Ready that reached a newer head (ADR-1298: no
unreviewed head may leave draft). GitHub's `markPullRequestReadyForReview` takes no expected head, so a push between
the revalidation below and the write marks the newer head ready. The Ready is answered with the head GitHub marked
(`live._READY`, the write's own answer, E-93); when it is another head than the intent's, this job records the
compensation for exactly that head in the outcome's transaction (step 3), for every pull request it readied. Only for
an answer without the head does auto-merge's report fall back to the reader (`readying.revert`).

The writes go through the coordinator role's `pull.lifecycle` writer of the organization (ADR-1759 section 7:
`prflow.live.GitHubWriter`, its `ready` and `draft_hold`, reached through `OrgWriters.writer_of(org)`), never through
the merge executor's protected `merge` token (E-93: that sends nothing but the approved merge). The pull request's node
ID is the central reader's (`hub.core_pull.node_id`, E-93), given to the writer instead of a read of its own.

Every `INTERVAL_SECONDS` one pass (`run_pass`) takes those intents without any row in `hub.core_pull_intent_run`,
recorded within `store.LIVE_WINDOW`, oldest first, in pages of `LIMIT` after the last one it read (a cursor of
`recorded_at` and `id`): it reads the next page while the page was full and fewer than `LIMIT` intents got an outcome,
at most `PAGES` pages, so intents deferred for want of facts never starve newer ones. It carries each out at most once,
as `prflow.live` carries out its writes (its lock class `live.LOCK`, its rows `live.CLAIMED`):

0. First the read-only revalidation of step 1 without a lock - the reader's row, the hub's facts, the
   node ID the reader keeps and the organization's writer: an intent it defers or refuses is never claimed.
1. In a first transaction, under the advisory lock of the key taken without waiting, the intent is revalidated against
   the reader's newest row (`store.read_pull`): another organization than the intent's is `refused:foreign_org`; a pull
   request that is no longer open at exactly the intent's head, or - for a `ready` - no draft any more (for a
   `draft_hold`: a draft already), is `stale`; for a `ready` the hub's facts of exactly that head
   (`facts.FactsAssessor`) are asked again and must still allow Ready (`readying.refusal_of`: no person's hold - for a
   session's intent read for the account the session acts as, `detail.actor` -, Review 1 and a clean Review 2) - a
   refusal is `stale`; auto-merge's own Ready is `stale` as well once the pull request comes from no admin of the
   organization any more and no merge order covers it (`_by_admin`: a role that was taken or an order that ended after
   the intent was recorded; a session's Ready never depended on either); no fresh facts, a hold that did not read
   yet, no node ID, no writer of the organization or one that cannot say yet whether it reaches the repository
   (`live.OrgWriters.decides`) leave it for the next pass. A `draft_hold` is `stale` when the reader saw a draft change
   of the pull request at or after the intent was recorded, or when the new head got its own clean reviews, and it
   waits without the facts of exactly the current head; it is written back only when the kept timeline names the
   coordinator role's App within the readied Ready's own write and no other hub Ready after its claim (`_reviewed`,
   `_hub_wrote`: a person's, a session's or another hub Ready is never undone, also when GitHub answered the readied
   Ready with the newer head).
   Then it is claimed.
2. Outside every transaction the organization's writer writes it (`Writer.write` of a `live.Write` with the node ID in
   its detail): no call holds a row or a lock a request waits for (ADR-1191 section 3).
3. A second transaction records the outcome - `done`, `refused:<code>` or `failed` - at the time the write ended, and
   for a Ready GitHub answered for another head the compensation of that head (`_reverted`).
4. After that commit a Ready of exactly the decided head goes on to the merge in the same pass (`_followed`,
   `agent_hub.automerge.ownready`, ADR-3487): the kept facts stay those of the head, the merge is decided at once and
   handed to the merge executor, with no delivery, read or sweep between the two.

A Ready that ends without the write - `stale`, `refused:<code>`, `failed`, or never run within `store.LIVE_WINDOW` -
is told to the task and wanted again by auto-merge (`agent_hub.operations.readying.failed`,
`agent_hub.automerge.store._ready_failed`), never lost silently. One that failed for a reason that passes by itself
(`store.READY_PASSES`: it never left the hub, a rate limit, a server error, no answer) uses up none of the attempts of
its head and is wanted again after a growing wait. While the provider waits out a rate limit, an intent waits without a
claim only with the full writer, which says so (`full_writer.FullWriter.paused`, `OrgWriters.waits`); the
Ready-only writer (`ready_writer.ReadyWriter`) does not, so the intent is claimed and ends
`refused:unsent_throttled`. A Ready that timed out after it was sent is recorded
`refused:timeout`: GitHub may have carried it out, so it gets the compensation of an unclear one (`unclear`).

Where the organization has no writer of the coordinator role (`live.WRITER` registers none for it), nothing is written
and the registration refuses Ready with `hub_writer_unavailable` before (`readying.writes_for`), so no session waits
for an intent nobody writes; auto-merge tells the task `ready_writer_unavailable`. No feature switch of its own: the
removal from the runners is unconditional.
"""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Callable, Mapping, Sequence
from datetime import datetime, timedelta
from typing import Any, cast
from uuid import UUID

from agent_hub.crypto.ids import uuid7
from agent_hub.db import advisory
from agent_hub.db.pool import transaction
from agent_hub.jobs import Job

from . import live, plan, store
from .facts import FactsAssessor

LOG = logging.getLogger("agent_hub.prflow")
MODE = "hub"
"""The mode of the intents this job carries out (`agent_hub.operations.readying.MODE`)."""
READY, REVERT = "ready", "draft_hold"
"""The kinds this job carries out: the hub's Ready and its compensation back to draft (`live.GitHubWriter` writes both
through `pull.lifecycle`)."""
JOB = "prflow.ready"
INTERVAL_SECONDS = 10.0
"""The period without a wake: a decision that recorded a Ready wakes the job at once (`hubdecide`, ADR-2939)."""
LIMIT = 50
PAGES = 10
"""The most pages of `LIMIT` pending intents one pass reads (`live.PAGES`), so intents deferred for want of fresh facts
never starve newer ones and a pass still ends."""
_PENDING = (
    "WITH p AS MATERIALIZED (SELECT i.org_id, i.key, i.recorded_at, i.id FROM hub.core_pull_intent i"
    " WHERE i.recorded_at > %s AND (i.recorded_at, i.id) > (%s, %s) AND i.mode = 'hub'"
    " AND NOT EXISTS (SELECT 1 FROM hub.core_pull_intent_run r WHERE r.org_id = i.org_id AND r.key = i.key)"
    " ORDER BY i.recorded_at, i.id LIMIT %s)"
    " SELECT i.org_id, i.repo_id, i.number, i.head_sha, i.kind, i.key, i.detail, i.recorded_at, i.id FROM p"
    " JOIN hub.core_pull_intent i ON i.org_id = p.org_id AND i.key = p.key ORDER BY p.recorded_at, p.id"
)
"""The next page of pending intents after a position (`recorded_at`, `id`) of the pass (as `live._PENDING`), on the
partial index `core_pull_intent_hub` (every intent of the mode `hub` is a `ready` or a `draft_hold`). The page is
found on the index alone (`p`: `org_id` and `key` are included), so an intent that already ran is never fetched from
the table; only the at most `LIMIT` rows of the page are read whole (`core_pull_intent_key`): fetching every scanned
intent took 101 ms once with a cold cache at 200 000 rows (ADR-1191)."""
NODE = live.NODE
"""GitHub's node ID of the pull request as the central reader keeps it."""
DRAFT_SINCE = (
    "WITH w AS MATERIALIZED (SELECT min(r.ran_at) AS start FROM hub.core_pull_intent_run r"
    " WHERE r.org_id = %(org)s AND r.key = %(readied_key)s),"
    " own AS MATERIALIZED (SELECT c.id FROM hub.core_pull_change c WHERE c.repo_id = %(repo)s"
    " AND c.number = %(number)s AND c.kind = 'draft' AND c.at >= (SELECT w.start FROM w) AND c.to_value = 'false'"
    " ORDER BY c.at, c.id LIMIT 1)"
    " SELECT EXISTS (SELECT 1 FROM hub.core_pull_change d WHERE d.repo_id = %(repo)s AND d.number = %(number)s"
    " AND d.kind = 'draft' AND d.at >= %(since)s"
    " AND (d.to_value = 'true' OR d.id IS DISTINCT FROM (SELECT own.id FROM own)))"
)
"""A draft change of the pull request the reader saw at or after a compensation was recorded (`since`) that is not the
race's own (Review 1 of 5e62e4d and of ed870a6): the reader records the newer head leaving draft through the hub's
Ready at its own read time, after the compensation was recorded and as late as its reconciliation, so the first draft
change to false at or after the claim of exactly the Ready that wrote (`own`; `readied_key`, the compensation's
`detail.readied_key`, Review 1 of 2c4f3cb - another Ready of the same head, stale later or never run, never moves the
start) is the race's own and is ignored, without an upper bound - any later Ready of a person or a session needs a
change to true first, which counts, as does any other change to false. Every bound is an index condition (scalar
subqueries, so a generic plan never reads the pull request's older draft history; the run's key,
`core_pull_change_cycle`)."""


def _own(row: Sequence[Any]) -> int | None:
    """The account a session's intent acts as (`detail.actor`, `readying.record`); None for auto-merge's own."""
    detail = row[6]
    found = detail.get("actor") if isinstance(detail, dict) else None
    return found if isinstance(found, int) and not isinstance(found, bool) else None


def _by_itself(row: Sequence[Any]) -> bool:
    """The intent is a Ready the hub decided by itself (auto-merge's, `readying.ordered`), not a session's request."""
    detail = row[6]
    return row[4] == READY and isinstance(detail, dict) and detail.get("origin") == "auto_merge"


def _by_admin(connection: Any, row: Sequence[Any], now: datetime, marked: list[UUID]) -> bool:
    """Whether the hub may still take the pull request out of draft by itself (`conditions.NOT_ADMIN`): it comes from
    an admin or from a person whose pull requests the hub merges at once (`agent_hub.automerge.owners.ADMIN_OR_OWNER`),
    an open merge order covers it (`orders.COVERS_PULL`), or an admin of the repository released its rules documents at
    its present head (`rulesrelease.CORE`). First, at the hub's time `now`, the sign of every newest
    kept read of the default branch older than `heads.MAX_AGE_S` (`heads.expire`), as the executor asks it
    (`owners.holds`), so a merge owner's head proof never decides Ready on a read older than that (follow-up of #4526,
    point R2); the repositories it marked go into `marked` (`asked.after_commit` around the caller's transaction)."""
    from agent_hub.automerge import heads, orders, owners, rulesrelease  # noqa: PLC0415 - `automerge` imports this

    marked.extend(heads.expire(connection, now))
    question = (
        f"SELECT {owners.ADMIN_OR_OWNER} OR {orders.COVERS_PULL} OR {rulesrelease.CORE} FROM hub.core_pull p"
        " WHERE p.repo_id = %s AND p.number = %s"
    )
    found = connection.execute(question, (row[1], int(row[2]))).fetchone()
    return found is not None and found[0] is True


def _refusal_of(connection: Any, pull: store.Pull, own: int | None = None) -> str | None:
    """`readying.refusal_of` of the facts of exactly the head; `deferred` without them (step 1)."""
    from agent_hub.operations import readying  # noqa: PLC0415 - `operations` imports this package

    try:
        with connection.transaction():  # a savepoint: a failed statement of the assessor never ends the claim
            assessment = FactsAssessor().assess(connection, pull)
    except Exception:
        LOG.exception("prflow.ready assessor repo=%s number=%d failed", pull.repo_id, pull.view.number)
        return live.DEFERRED
    if assessment is None or assessment.head_sha != pull.view.head_sha:
        return live.DEFERRED
    found = readying.refusal_of(assessment, own)
    if found == "facts_unavailable":
        return live.DEFERRED  # a hold that did not read (`unavailable`, or facts built before it): read again next pass
    return None if found is None else "stale"


def _allowed_now(pull: store.Pull | None, row: Sequence[Any]) -> bool:
    """The reader's row still allows the write: the intent's organization and open; for a `ready` a draft at exactly
    its head; for its compensation (`REVERT`, Review 1 of ed870a6) out of draft at any head other than the readied one
    - a second push after the race (B, then C) leaves C as unreviewed as B, so the compensation follows the reader's
    current head."""
    if pull is None or pull.org_id != row[0] or pull.view.state != "open":
        return False
    if row[4] == READY:
        return pull.view.head_sha == str(row[3]) and pull.view.draft
    return not pull.view.draft and pull.view.head_sha != _readied_head(row)


def _readied_head(row: Sequence[Any], field: str = "readied_head") -> str:
    """The head the hub's Ready was decided for, of a compensation (`detail.readied_head`; with `field` `readied_key`
    the key of exactly the Ready that wrote); empty without it."""
    detail = row[6]
    found = detail.get(field) if isinstance(detail, dict) else None
    return found if isinstance(found, str) else ""


def _behind(connection: Any, pull: store.Pull | None, row: Sequence[Any]) -> bool:
    """The reader has not caught up with a compensation's race yet (Review 1 of 5e62e4d): its row of the intent's
    organization is open and still shows the readied head, or a newer head still a draft (the delivery of the push came
    before the one of the Ready) while it saw no draft change since the compensation other than the race's own (a draft
    a person or a session made is `stale` instead, `_changed`). The intent waits (`DEFERRED`), at most
    `store.LIVE_WINDOW` (`_PENDING`)."""
    if pull is None or row[4] != REVERT or pull.org_id != row[0] or pull.view.state != "open":
        return False
    if pull.view.head_sha == _readied_head(row):
        return True
    return pull.view.draft and not _changed(connection, row)


def _changed(connection: Any, row: Sequence[Any]) -> bool:
    """The reader saw a draft change since the compensation was recorded that is not the race's own (`DRAFT_SINCE`)."""
    params = {
        "repo": row[1],
        "number": int(row[2]),
        "org": row[0],
        "readied_key": _readied_head(row, "readied_key"),
        "since": row[7],
    }
    return bool(connection.execute(DRAFT_SINCE, params).fetchone()[0])


RUN_TIMES = "SELECT min(ran_at), max(ran_at) FROM hub.core_pull_intent_run WHERE org_id = %s AND key = %s"
"""The claim and the newest row of one Ready's runs (the run's unique key)."""


def _unsure(row: Sequence[Any]) -> bool:
    """A compensation of a Ready whose answer or outcome does not say whether it reached a newer head
    (`detail.unclear`)."""
    detail = row[6]
    return isinstance(detail, dict) and detail.get("unclear") is True


def _claimed_at(connection: Any, row: Sequence[Any]) -> tuple[datetime, datetime] | None:
    """The claim and the newest run row of the readied Ready of a compensation (`RUN_TIMES`); None without a run."""
    times = connection.execute(RUN_TIMES, (row[0], _readied_head(row, "readied_key"))).fetchone()
    return None if times is None or times[0] is None else (times[0], times[1])


def _seen(connection: Any, row: Sequence[Any], seen_ready: Callable[..., bool]) -> bool:
    """For a compensation of a Ready whose outcome does not say whether it wrote (`detail.unclear`, Review 1 of
    72ab7f8): the reader saw the readied head leave draft before a newer head, or someone else's Ready after it
    (`readying.seen_ready`) - then the Ready wrote at the readied head, or never, and a newer head is a later push of
    the task's own. A compensation of a Ready that named the newer head asks nothing (False)."""
    if not _unsure(row):
        return False
    times = _claimed_at(connection, row)
    if times is None:
        return False
    return seen_ready(connection, row[1], int(row[2]), times[0], times[1], bounded=False)


CLOCK_SKEW_LIMIT = timedelta(seconds=5)
"""The allowance between the hub's clock (the claim, with microseconds) and GitHub's (the timeline's `created_at`, in
whole seconds): a write in the claim's own second, or on a clock a little behind, still counts as after the claim
(Review 1 of 0ba7ad6)."""
OTHER_READY = (
    "SELECT DISTINCT i.key, i.head_sha FROM hub.core_pull_intent i JOIN hub.core_pull_intent_run r"
    " ON r.org_id = i.org_id AND r.key = i.key AND r.outcome IN ('claimed', 'done') AND r.ran_at > %s"
    " WHERE i.repo_id = %s AND i.number = %s AND i.recorded_at >= %s AND i.kind = 'ready' AND i.mode = 'hub'"
    " AND i.key <> %s AND (i.head_sha <> %s OR r.outcome = 'done')"
)
"""The other hub Readies of the pull request claimed or written after the readied Ready's claim less
`CLOCK_SKEW_LIMIT` (Review 1 of 0ba7ad6 and of 53ec47b: the evidence window starts there as well), with their keys and
heads: the App's `ready_for_review` may be that one's legitimate write, so it is no evidence of the readied Ready's own
write. A Ready of another head counts once claimed; a retry of the readied head itself (auto-merge's next attempt after
`readying.failed`, or H3e and auto-merge on the same head) is returned only once it ended `done` (Review 1 of 463c859
and c8ead03): while it is only claimed it readies the same head and the race's newer head stays unreviewed, but a
retry that wrote is a legitimate Ready of the reviewed head, and the App's event and the draft change of a later push
read together with it are that retry's, not the readied Ready's. Such a retry counts only when no compensation of it
is recorded under either key (`RECORDED_KEYS`, `_other_ready`, Review 1 of 5b8c774 and of fe143f6): the job records
one in the outcome's transaction whenever GitHub's answer did not name exactly the retry's own head - the clear one
for an answer with another head, the unclear one for an answer without a head -, so a retry with either is not known
to have written the reviewed head and is no proven legitimate Ready of it; one without either was answered with its
own head. Bounded by `store.LIVE_WINDOW` before the claim (an intent is claimed at most that long after its record);
`core_pull_intent_pull` with repository and number, `recorded_at` checked in the index, then the run's key."""
RECORDED_KEYS = "SELECT key FROM hub.core_pull_intent WHERE org_id = %s AND key = ANY(%s)"
"""Which of the given intent keys are recorded (`core_pull_intent_key`): the compensations, clear and unclear, of the
done retries of the readied head `OTHER_READY` returned."""
WRITTEN_BACK = (
    "SELECT EXISTS (SELECT 1 FROM hub.core_pull_intent i JOIN hub.core_pull_intent_run r ON r.org_id = i.org_id"
    " AND r.key = i.key AND r.outcome = 'done' AND r.ran_at >= %s"
    " WHERE i.repo_id = %s AND i.number = %s AND i.recorded_at >= %s AND i.kind = 'draft_hold' AND i.mode = 'hub'"
    " AND i.key <> %s)"
)
"""Another compensation of the pull request was written back to draft at or after the readied Ready's newest run row
(Review 1 of 5b8c774): `convertPullRequestToDraft` acts on the pull request, not on a head, so whatever the readied
Ready's write made ready is a draft again - two Readies of one head that both raced write it back once. Bounded as
`OTHER_READY` (`core_pull_intent_pull`, then the run's key)."""


def _other_ready(connection: Any, row: Sequence[Any], full_name: str, after: datetime, since: datetime) -> bool:
    """Another hub Ready counts against the evidence of the readied one (`OTHER_READY`): one of another head, or a done
    retry of the readied head without a compensation under either key (`RECORDED_KEYS`, Review 1 of 5b8c774 and of
    fe143f6)."""
    readied_key, readied_head = _readied_head(row, "readied_key"), _readied_head(row)
    found = connection.execute(OTHER_READY, (after, row[1], int(row[2]), since, readied_key, readied_head)).fetchall()
    if any(str(head) != readied_head for _, head in found):
        return True
    if not found:
        return False
    # both keys of each retry: the clear one (GitHub answered another head) and the unclear one (an answer without a
    # head, or an outcome that does not say whether it wrote; Review 1 of fe143f6)
    wanted = {
        compensation(full_name, int(row[2]), readied_head, str(key), unclear=unsure)[0]: str(key)
        for key, _ in found
        for unsure in (False, True)
    }
    recorded = {str(key) for (key,) in connection.execute(RECORDED_KEYS, (row[0], list(wanted))).fetchall()}
    compensated = {wanted[key] for key in recorded}
    return any(str(key) not in compensated for key, _ in found)


def _hub_wrote(connection: Any, row: Sequence[Any], ready_hold: object, full_name: str) -> str | None:
    """The positive evidence every compensation needs before it writes back (Review 1 of f98a351 for an unclear one, of
    53ec47b for one GitHub answered with the newer head, which the mutation answers alike on a pull request already out
    of draft; ADR-1939 section 2): the kept fact of the current head (`hubfacts.READY_HOLD`, its `ready`, from the
    timeline the fact build already reads - no read of GitHub, E-93) names the coordinator role's App as who took the
    pull request out of draft last, at or after the readied Ready's claim (to GitHub's whole second, less
    `CLOCK_SKEW_LIMIT`) and no later than `readying.CLAIM_WINDOW` after its newest run row, while no other hub Ready of
    another head of the pull request was claimed or written after that claim, from `CLOCK_SKEW_LIMIT` before it
    (`OTHER_READY`: the App's event may be that one's, Review 1 of 0ba7ad6; a retry of the readied head counts only
    once it ended `done`, Review 1 of 463c859 and c8ead03, and only without a compensation of its own under either
    key, Review 1 of 5b8c774 and of fe143f6), and no other compensation of the pull request was written back after
    the readied Ready's newest run row (`WRITTEN_BACK`: the pull request is a draft again, so two Readies that both
    raced are written back once; `full_name` names the pull request's repository for the compensation keys;
    `_superseded`). `DEFERRED` while the fact does not read (a build before it, a timeline that did not read: the
    intent waits, at most `store.LIVE_WINDOW`); `stale` when a person, another bot or app, or an event outside that
    window took it out of draft - the hub's Ready never wrote, so it never undoes that Ready; None with the evidence."""
    from agent_hub.operations import readying  # noqa: PLC0415 - `operations` imports this package

    ready = ready_hold.get("ready", "missing") if isinstance(ready_hold, Mapping) else "missing"
    if ready == "missing" or ready is None:
        return live.DEFERRED
    if not isinstance(ready, Mapping) or ready.get("by") != "hub" or not isinstance(ready.get("at"), str):
        return "stale"
    times = _claimed_at(connection, row)
    try:
        at = datetime.fromisoformat(str(ready["at"]).replace("Z", "+00:00"))
    except ValueError:
        return "stale"
    if times is None or at.tzinfo is None:
        return "stale"
    claimed, last = times
    # the readied Ready's own write: from its claim (GitHub's whole seconds, `CLOCK_SKEW_LIMIT`) up to `CLAIM_WINDOW`
    # after its newest run row, and no other hub Ready of another head claimed or written meanwhile, nor a retry of the
    # readied head that wrote
    if not claimed.replace(microsecond=0) - CLOCK_SKEW_LIMIT <= at <= last + readying.CLAIM_WINDOW:
        return "stale"
    return "stale" if _superseded(connection, row, full_name, claimed, last) else None


def _superseded(connection: Any, row: Sequence[Any], full_name: str, claimed: datetime, last: datetime) -> bool:
    """Another hub write accounts for the App's event or already undid the readied Ready's write (`_hub_wrote`):
    another hub Ready that ran from `CLOCK_SKEW_LIMIT` before the claim on - the evidence window reaches that far back,
    so its App event could be read as the readied Ready's (Review 1 of 53ec47b: one that readied the pull request right
    before this Ready's claim; `_other_ready`) -, or another compensation that set the pull request back to draft after
    this Ready's write (`WRITTEN_BACK`, Review 1 of 5b8c774)."""
    since = claimed - store.LIVE_WINDOW
    if _other_ready(connection, row, full_name, claimed - CLOCK_SKEW_LIMIT, since):
        return True
    written = connection.execute(WRITTEN_BACK, (last, row[1], int(row[2]), since, str(row[5]))).fetchone()
    return written is not None and bool(written[0])


def _reviewed(connection: Any, pull: store.Pull, row: Sequence[Any]) -> str | None:
    """The revalidation of a compensation (`REVERT`, Review 1 of c1d150c, 5e62e4d and ed870a6) against the reader's
    current head: `stale` when the reader saw a draft change of the pull request at or after the intent was recorded
    other than the race's own (`DRAFT_SINCE`: a person or a session took it back to draft, or marked it ready again,
    while the intent waited up to `store.LIVE_WINDOW`) or when the current head got its own clean reviews
    (`readying.refusal_of` is None: it may stay ready); `DEFERRED` when the assessor failed.

    Every compensation - also one of a Ready GitHub answered with the newer head (Review 1 of 53ec47b) - writes back
    only on positive evidence that the readied Ready's own write took the pull request out of draft (`_hub_wrote`): the
    mutation also succeeds on a pull request that is no draft any more and answers the newer head alike, so an answer
    with the newer head does not say who made it ready - a person, a session or another hub Ready before the write.
    `DEFERRED` while the facts of exactly the current head do not read or do not name it yet (at most
    `store.LIVE_WINDOW`); `stale` for a person, another bot or app, an event outside the readied Ready's own write, or
    another hub Ready after its claim (`OTHER_READY`); else None (written back to draft)."""
    from agent_hub.operations import readying  # noqa: PLC0415 - `operations` imports this package

    if _changed(connection, row) or _seen(connection, row, readying.seen_ready):
        return "stale"
    try:
        with connection.transaction():  # a savepoint: a failed statement of the assessor never ends the claim
            assessment = FactsAssessor().assess(connection, pull)
    except Exception:
        LOG.exception("prflow.ready assessor repo=%s number=%d failed", pull.repo_id, pull.view.number)
        return live.DEFERRED
    if assessment is None or assessment.head_sha != pull.view.head_sha:
        return live.DEFERRED  # the facts of exactly the current head, built after its change: it waits
    if readying.refusal_of(assessment) is None:
        return "stale"  # the current head's own clean reviews: it may stay ready
    # the evidence of the hub's own write, for every compensation (Review 1 of f98a351 and of 53ec47b)
    return _hub_wrote(connection, row, assessment.ready_hold, pull.full_name)


def _decided(
    connection: Any,
    pull: store.Pull,
    row: Sequence[Any],
    writers: live.OrgWriters,
    now: datetime,
    *,
    marked: list[UUID],
) -> str | None:
    """The revalidation of an intent the reader's row allows (steps 0 and 1): the node ID the reader keeps; `DEFERRED`
    while the facts, the node ID or the organization's writer (`OrgWriters.decides`) are missing for now; `stale` when
    the facts refuse a Ready or no longer call for its compensation (`_reviewed`), and for auto-merge's own Ready of a
    pull request the hub may no longer take out of draft by itself (`_by_admin`)."""
    if _by_itself(row) and not _by_admin(connection, row, now, marked):
        return "stale"
    refused = _refusal_of(connection, pull, _own(row)) if row[4] == READY else _reviewed(connection, pull, row)
    if refused is not None:
        return refused
    named = connection.execute(NODE, (row[1], int(row[2]))).fetchone()
    node = None if named is None else named[0]
    org = cast(UUID, row[0])
    if not isinstance(node, str) or not writers.decides(org, pull.full_name) or writers.waits(org):
        # the reader has not read the node ID yet, the organization has no writer now or one that waits out a rate
        # limit, or GitHub did not answer yet whether it reaches the repository: the intent keeps its one claim
        return live.DEFERRED
    return node


def _prepared(pool: Any, row: Sequence[Any], writers: live.OrgWriters, now: datetime) -> str | None:
    """Step 0 (module docstring): the node ID; `DEFERRED` while something is missing for now; None when the reader's
    row or the hub's facts no longer allow the write (the claim records why)."""
    from agent_hub.automerge import asked  # noqa: PLC0415 - `automerge` imports this package

    with asked.after_commit() as marked, transaction(pool) as connection:
        pull = store.read_pull(connection, cast(UUID, row[1]), int(row[2]))
        if _behind(connection, pull, row):
            return live.DEFERRED
        if pull is None or not _allowed_now(pull, row):
            return None
        found = _decided(connection, pull, row, writers, now, marked=marked)
    return None if found == "stale" else found


def _claim(
    connection: Any, row: Sequence[Any], now: datetime, writers: live.OrgWriters, marked: list[UUID]
) -> tuple[str | None, live.Write | None]:
    """Step 1: (`stale` or `FOREIGN`, None) recorded at once, (`DEFERRED`, None) left for the next pass, (`claimed`,
    the write) claimed, (None, None) when another process holds or claimed it. `marked` as in `_by_admin`."""
    org, key = cast(UUID, row[0]), str(row[5])
    locked = connection.execute("SELECT pg_try_advisory_xact_lock(%s, hashtext(%s))", (live.LOCK, key)).fetchone()
    if not locked or not locked[0] or connection.execute(live._RAN, (org, key)).fetchone() is not None:
        return None, None
    pull = store.read_pull(connection, cast(UUID, row[1]), int(row[2]))
    if _behind(connection, pull, row):
        return live.DEFERRED, None
    if pull is None or not _allowed_now(pull, row):
        found = live.FOREIGN if pull is not None and pull.org_id != org else "stale"
        connection.execute(live._RUN, (uuid7(), org, key, found, now))
        return found, None
    node = _decided(connection, pull, row, writers, now, marked=marked)
    if node == live.DEFERRED:
        return live.DEFERRED, None
    if node == "stale":
        connection.execute(live._RUN, (uuid7(), org, key, "stale", now))
        return "stale", None
    connection.execute(live._RUN, (uuid7(), org, key, live.CLAIMED, now))
    detail = {**(row[6] if isinstance(row[6], dict) else {}), "node_id": node}
    # a Ready writes its own head; a compensation the reader's current head (`_allowed_now`)
    head = str(row[3]) if row[4] == READY else pull.view.head_sha
    write = live.Write(
        pull.full_name, int(row[2]), pull.view.head_ref, head, str(row[4]), detail, org=org, base=pull.view.base
    )
    return live.CLAIMED, write


def _written(writers: live.OrgWriters, write: live.Write) -> tuple[str, str | None]:
    """Step 2, outside every transaction: the outcome of the one write through the organization's writer, and the head
    GitHub answered for a Ready (`live._READY`; None for every other write or an answer without it). A write that
    provably never left the hub (`WriteRefused.unsent`) is `refused:unsent_<code>` and one GitHub answered with its own
    rate limit (`WriteRefused.declined`) `refused:limited_<code>`, as in `prflow.live`: GitHub carried out neither, so
    neither is `unclear`, and neither is an attempt of the head (`store.READY_PASSES`)."""
    try:
        answered = writers.write(write)
    except live.WriteRefused as refused:
        mark = "unsent_" if refused.unsent else "limited_" if refused.declined else ""
        return _refused(f"{mark}{refused.code}"), None
    except Exception:  # an error the writer did not name is recorded as `failed` and never stops the pass
        LOG.exception("prflow.ready repo=%s number=%d org=%s failed", write.repo, write.number, write.org)
        return "failed", None
    return "done", answered if isinstance(answered, str) else None


def unclear(outcome: str) -> bool:
    """An outcome that is compensated because GitHub may have carried out the Ready (Review 1 of 72ab7f8, ADR-1298,
    `store.READY_UNCLEAR`): `failed` (an error the writer did not name), `refused:github_5xx` (a gateway status after
    the mutation), `refused:timeout`, `refused:unreachable` (the connection broke) or `refused:invalid_answer` (an
    answer it could not read). One that never left the hub is named so (`refused:unsent_<code>`) and is none of them."""
    return re.search(store.READY_UNCLEAR, outcome) is not None


def compensation(
    full_name: str, number: int, readied: str, readied_key: str, *, unclear: bool = False
) -> tuple[str, dict[str, Any]]:
    """The key and detail of the compensation of the hub's Ready of `readied` that reached another head: one per Ready
    (`readied_key`) whatever head it reached or the reader shows later (Review 1 of ed870a6: a second push follows the
    reader's current head, `_allowed_now`), the same key `readying.revert` looks up and records, so it is recorded once
    by whichever finds it first, and a later Ready of the same head that races again records its own (Review 1 of
    9514847: a compensation keyed per readied head made a second race's insert do nothing). The detail names exactly
    the Ready that wrote (`readied_key`, Review 1 of 2c4f3cb), whose claim `DRAFT_SINCE` counts the race's own change
    from."""
    # one per Ready, clear or unclear (two keys apart, so the job's clear one and an unclear one never collide)
    attempt = f"revert-unclear:{readied_key}" if unclear else f"revert:{readied_key}"
    key = plan.intent_key(full_name, number, readied, REVERT, attempt)
    detail: dict[str, Any] = {"origin": "revert", "readied_head": readied, "readied_key": readied_key}
    if unclear:
        detail["unclear"] = True  # a Ready whose outcome does not say whether it wrote (`_reviewed`, `SEEN_READY`)
    return key, detail


def _reverted(
    connection: Any, row: Sequence[Any], write: live.Write, answered: str, at: datetime, *, unsure: bool = False
) -> bool:
    """Step 3 of a Ready GitHub answered for another head than the intent's (a push between the revalidation and the
    write; the mutation takes no expected head, ADR-1298): one `draft_hold` intent of the mode `hub` for exactly the
    answered head, in the outcome's transaction, for every pull request the hub readied - auto-merge's link or not.
    With `unsure` the Ready's outcome does not say whether it wrote (`unclear`, Review 1 of 72ab7f8): the intent names
    the readied head and is written only for a newer head the reader shows out of draft by the race (`_behind`,
    `_reviewed`). Either is written back to draft by a later pass only after `_reviewed`, and only on the kept
    timeline's evidence that this Ready's own write took the pull request out of draft (`_hub_wrote`, Review 1 of
    53ec47b): `markPullRequestReadyForReview` also succeeds on a pull request already out of draft - a person's, a
    session's or another hub Ready's - and answers the newer head alike, so the answer alone never undoes that Ready.
    Whether it was new."""
    key, detail = compensation(write.repo, write.number, write.head_sha, str(row[5]), unclear=unsure)
    added = connection.execute(
        store._RECORD,
        (uuid7(), row[0], row[1], int(row[2]), answered, REVERT, key, MODE, json.dumps(detail, sort_keys=True), at),
    )
    return bool(added.rowcount)


def _refused(code: str) -> str:
    """`refused:<code>` in the form of `hub.core_pull_intent_run.outcome` (`[a-z0-9_]{1,40}`)."""
    return "refused:" + (re.sub(r"[^a-z0-9_]", "_", code.lower())[:40] or "unknown")


def _one(
    pool: Any,
    row: Sequence[Any],
    now: datetime,
    writers: live.OrgWriters,
    clock: Callable[[], datetime] | None = None,
    *,
    pace: live.Pace | None = None,
) -> str:
    """Steps 0 to 4 for one pending intent; the name it is counted by. The outcome's `ran_at` is the time the write
    ended (`clock`, never before the pass's `now`), so `readying.revert` measures from the write, not the pass. `pace`
    books the write and never holds it (`live`, "Pace")."""
    from agent_hub.automerge import asked  # noqa: PLC0415 - `automerge` imports this package

    try:
        if _prepared(pool, row, writers, now) == live.DEFERRED:
            return live.DEFERRED
        with asked.after_commit() as marked, transaction(pool) as connection:
            outcome, write = _claim(connection, row, now, writers, marked)
        if write is not None:
            if pace is not None:
                pace.spend(1)
            outcome, answered = _held_write(pool, row, writers, write)
            ended = now if clock is None else max(now, clock())
            with transaction(pool) as connection:
                connection.execute(live._RUN, (uuid7(), cast(UUID, row[0]), row[5], outcome, ended))
                if outcome == "done" and write.kind == READY and answered is not None and answered != write.head_sha:
                    _reverted(connection, row, write, str(answered), ended)
                elif write.kind == READY and (unclear(outcome) or (outcome == "done" and answered is None)):
                    # an outcome that does not say whether it wrote, or a Ready answered without its head (Review 1
                    # of 3879e59): the same unclear compensation, for every pull request
                    _reverted(connection, row, write, write.head_sha, ended, unsure=True)
            if outcome == "done" and write.kind == READY and answered == write.head_sha:
                _followed(pool, row, write, answered, clock or (lambda: ended))
    except Exception:  # one intent's failure is logged and never stops the others; a claim is never run again
        LOG.exception("prflow.ready key=%s failed", row[5])
        outcome = "error"
    return "locked" if outcome is None else outcome


def _followed(
    pool: Any, row: Sequence[Any], write: live.Write, answered: str | None, clock: Callable[[], datetime]
) -> None:
    """Step 4, after the commit of the outcome: the merge of the head the Ready just took out of draft is decided at
    once (`automerge.ownready`). A failure is logged and changes nothing of the Ready: its delivery goes on."""
    from agent_hub.automerge import ownready  # noqa: PLC0415 - `automerge` imports this package

    if not isinstance(answered, live.Marked):
        return  # a writer that knows no merge state
    try:
        ownready.follow(pool, clock, (cast(UUID, row[1]), write.number), write.repo, write.head_sha, answered.state)
    except Exception:
        LOG.exception("prflow.ready key=%s repo=%s number=%d not followed", row[5], write.repo, write.number)


_HOLD = "SELECT pg_advisory_lock(%s, hashtext(%s))"
_FREE = "SELECT pg_advisory_unlock(%s, hashtext(%s))"
_KEEPALIVE = (
    "SET tcp_keepalives_idle = 60",
    "SET tcp_keepalives_interval = 10",
    "SET tcp_keepalives_count = 6",
)
"""The server's keepalive on the held connection (Review 1 of 3879e59): a backend whose client is gone - the hub
stopped, or the network between them broke - notices it within 60 + 6 x 10 = 120 seconds (`readying.CLAIM_WINDOW`)
and ends, and its advisory lock with it, far within `store.LIVE_WINDOW`; a pass then closes the claim as stuck."""
_PLAIN = ("RESET tcp_keepalives_idle", "RESET tcp_keepalives_interval", "RESET tcp_keepalives_count")


def _held_write(pool: Any, row: Sequence[Any], writers: live.OrgWriters, write: live.Write) -> tuple[str, str | None]:
    """Step 2 under the claim's advisory lock (`live.LOCK` of the key, session-level on a connection that stays idle
    outside every transaction while GitHub answers; no request waits for it): while a process is still writing, its
    lock is held, so a later pass never closes that claim as stuck (`_unsettled`). The lock ends with the write, or
    with the connection's backend when the process stops or the connection breaks (`_KEEPALIVE` bounds that to
    `readying.CLAIM_WINDOW`). An error of the unlock never replaces the write's result (Review 1 of 3879e59): a failed
    unlock - an error or `false` - closes the connection (`agent_hub.db.advisory.unlock`), so the lock ends with its
    backend and never stays on a pooled connection, it is logged at error level, and the result is returned and
    recorded."""
    key = str(row[5])
    with pool.connection() as held:
        for setting in _KEEPALIVE:
            held.execute(setting)
        held.execute(_HOLD, (live.LOCK, key))
        held.commit()
        try:
            return _written(writers, write)
        finally:
            # a failed unlock closes the connection, so the lock never stays on a pooled one
            if advisory.unlock(held, _FREE, (live.LOCK, key), key=(live.LOCK, key), owner="prflow.ready"):
                try:
                    for setting in _PLAIN:
                        held.execute(setting)
                    held.commit()
                except Exception:  # the result of the write stays; the pool discards a broken connection
                    LOG.exception("prflow.ready reset of the keepalive key=%s failed", key)


SLICE = 200
"""The hub Readies of the window one `STUCK` checks. Each costs up to three random page reads (its claim's index page
and row, its outcome's index page), so an unbounded window grew with the Readies of the hour: 2 050 of them took 93 ms
with an empty cache, 84 ms of it reading, and 122 ms once (ADR-1191). A slice bounds every statement, whatever the
hour holds."""
WINDOW = (
    "SELECT i.org_id, i.key, i.recorded_at, i.id FROM hub.core_pull_intent i"
    " WHERE i.recorded_at > %s AND (i.recorded_at, i.id) > (%s, %s) AND i.mode = 'hub' AND i.kind = 'ready'"
    " ORDER BY i.recorded_at, i.id LIMIT %s"
)
"""The next `SLICE` hub Readies after a position (`recorded_at`, `id`), ended or not, from the partial index
`core_pull_intent_hub` alone (`kind`, `org_id` and `key` are included, so no row of the table is fetched)."""
STUCK = (
    "WITH w AS MATERIALIZED (SELECT u.org_id, u.key, u.recorded_at, u.id"
    " FROM unnest(%s::uuid[], %s::text[], %s::timestamptz[], %s::uuid[]) AS u (org_id, key, recorded_at, id)),"
    " s AS MATERIALIZED (SELECT w.org_id, w.key, w.recorded_at, w.id FROM w"
    " JOIN LATERAL (SELECT c.ran_at FROM hub.core_pull_intent_run c WHERE c.org_id = w.org_id AND c.key = w.key"
    " AND c.outcome = 'claimed' LIMIT 1) c ON true"
    " LEFT JOIN LATERAL (SELECT 1 AS ended FROM hub.core_pull_intent_run o WHERE o.org_id = w.org_id"
    " AND o.key = w.key AND o.outcome <> 'claimed' LIMIT 1) o ON true"
    " WHERE c.ran_at < %s AND o.ended IS NULL ORDER BY w.recorded_at, w.id LIMIT %s)"
    " SELECT i.org_id, i.repo_id, i.number, i.head_sha, i.kind, i.key, i.detail, i.recorded_at, i.id FROM s"
    " JOIN hub.core_pull_intent i ON i.org_id = s.org_id AND i.key = s.key ORDER BY s.recorded_at, s.id"
)
"""Those hub Readies of one slice (`WINDOW`) whose claim is older than `readying.CLAIM_WINDOW` and has no outcome (one
probe each of the run's keys, `core_pull_intent_run_key` and `core_pull_intent_run_outcome`): the hub stopped between
the claim and the outcome, perhaps after the write (Review of 5be361f: the job owns its claims). Only the at most
`LIMIT` stuck ones are read whole (`core_pull_intent_key`): reading every Ready of the window from the table took
103 ms once with a cold cache at 200 000 rows (the merge of develop at e46d4e3, ADR-1191)."""
_OUTCOME = "SELECT 1 FROM hub.core_pull_intent_run WHERE org_id = %s AND key = %s AND outcome <> 'claimed'"


def _unsettled(pool: Any, row: Sequence[Any], now: datetime) -> str | None:
    """A claim of a hub Ready without an outcome after `readying.CLAIM_WINDOW` (`STUCK`): under its advisory lock,
    taken without waiting - held, a process is still writing (`_held_write`) and it is left alone (`locked`) - the job
    closes its own claim `failed` (an end it cannot name) and records the compensation of a Ready whose outcome does
    not say whether it wrote (`detail.unclear`, `_reverted`), for every pull request: it waits while the reader shows
    the readied head, is written back to draft only for a newer head out of draft by the race and is `stale` when
    `readying.SEEN_READY` shows the Ready wrote at the readied head before a later push. None when another process
    settled it meanwhile."""
    org, key = cast(UUID, row[0]), str(row[5])
    with transaction(pool) as connection:
        locked = connection.execute("SELECT pg_try_advisory_xact_lock(%s, hashtext(%s))", (live.LOCK, key)).fetchone()
        if not locked or not locked[0]:
            return "locked"
        if connection.execute(_OUTCOME, (org, key)).fetchone() is not None:
            return None
        connection.execute(live._RUN, (uuid7(), org, key, "failed", now))
        pull = store.read_pull(connection, cast(UUID, row[1]), int(row[2]))
        if pull is not None:
            head = str(row[3])
            write = live.Write(pull.full_name, int(row[2]), pull.view.head_ref, head, READY, {}, org=org)
            _reverted(connection, row, write, head, now, unsure=True)
    return UNSETTLED


UNSETTLED = "unsettled"
"""The count of a stuck claim the pass closed (`_unsettled`)."""


def _stuck(pool: Any, now: datetime, claim_window: timedelta) -> list[Sequence[Any]]:
    """The oldest at most `LIMIT` stuck claims (`STUCK`) of the hub Readies recorded within `store.LIVE_WINDOW` plus
    `claim_window` (`readying.CLAIM_WINDOW`): the pending page claims up to the end of `store.LIVE_WINDOW`, and such a
    claim is stuck only `claim_window` later (Review 1 of 3879e59). The window is read slice by slice (`WINDOW`,
    `SLICE`), oldest first, each in a transaction of its own, to its end or until `LIMIT` were found."""
    start = now - store.LIVE_WINDOW - claim_window
    after: tuple[Any, Any] = (start, UUID(int=0))
    found: list[Sequence[Any]] = []
    while len(found) < LIMIT:
        with transaction(pool) as connection:
            window = connection.execute(WINDOW, (start, *after, SLICE)).fetchall()
            if window:
                columns = [list(column) for column in zip(*window, strict=True)]
                found += connection.execute(STUCK, (*columns, now - claim_window, LIMIT - len(found))).fetchall()
        if len(window) < SLICE:
            break
        after = (window[-1][2], window[-1][3])
    return found


def run_pass(
    pool: Any,
    now: datetime,
    writers: live.OrgWriters,
    clock: Callable[[], datetime] | None = None,
    *,
    pace: live.Pace | None = None,
) -> dict[str, int]:
    """One pass (module docstring); the count of each outcome. Nothing while no organization has a writer. `clock`
    stamps each outcome at the end of its write, and `pace` books the writes (`_one`). First the pass closes its stuck
    claims (`_stuck`, `_unsettled`), then it carries out the pending intents."""
    if not isinstance(writers, live.OrgWriters) or not writers.available():
        return {}
    from agent_hub.operations import readying  # noqa: PLC0415 - `operations` imports this package

    start = now - store.LIVE_WINDOW
    after: tuple[Any, Any] = (start, UUID(int=0))
    counted: dict[str, int] = {}
    handled = 0
    for row in _stuck(pool, now, readying.CLAIM_WINDOW):
        try:
            name = _unsettled(pool, row, now)
        except Exception:  # one claim's failure is logged and never stops the pass
            LOG.exception("prflow.ready stuck key=%s failed", row[5])
            name = "error"
        if name is not None:
            counted[name] = counted.get(name, 0) + 1
    for _ in range(PAGES):
        with transaction(pool) as connection:
            rows = connection.execute(_PENDING, (start, after[0], after[1], LIMIT)).fetchall()
        for row in rows:
            name = _one(pool, row, now, writers, clock, pace=pace)
            counted[name] = counted.get(name, 0) + 1
            handled += name not in (live.DEFERRED, "locked")
        if len(rows) < LIMIT or handled >= LIMIT:
            break
        after = (rows[-1][7], rows[-1][8])
    if counted:
        LOG.info("prflow.ready %s", " ".join(f"{name}={count}" for name, count in sorted(counted.items())))
    return counted


def sweep(context: Any) -> dict[str, int]:
    """The job: one pass with the coordinator role's writers of the organizations (`live.WRITER`, module docstring)."""
    return run_pass(context.pool, context.clock(), live.WRITER[0], context.clock, pace=live.PACE[0])


JOBS = (Job(JOB, INTERVAL_SECONDS, sweep, wakeable=True),)
