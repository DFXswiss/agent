"""The kept facts of a draft after its Ready (ADR-3487): a Ready changes the draft and nothing else, so the facts of the
same head take the new value instead of a whole build.

The Ready moves `hub.core_pull.changed_at` like every other change, and facts older than that time decide nothing
(`hubfacts.fresh`). `hubfacts._carry` keeps them for the new time only when each of these holds; any doubt, a restart of
the hub included, ends in the whole build as before:

- **Nothing else was delivered**: the delivery of the Ready changed only the draft (`pulls.told.Told.readied`), the kept
  facts knew the row's `changed_at` right before it, and the row still has the one right after it (`_SAME`). A check, a
  review record, a push, a label or a text that came in between or since moved one of the two times, and so did a
  GitHub review and, while the comments decide, an edited or deleted comment (`pulls.handoff.OUTDATED`).
- **GitHub's own answer says the same**: the pull request is asked once more, which its merge state needs anyway - a
  draft has none -, and everything it says beside the draft and the merge state is what the build of the draft read
  (`digest`), so a change whose delivery is still on its way shows as well.
- **The build of the draft is the one remembered** (`Drafted`): the same kept build, the same inputs of the hub's own
  tables and switches, the same proven tips of the base and of the default branch, whose files hold the trusted rules,
  both settled when the oldest answer about their files the build used was asked (`standing.settled`, `hubfacts.Used`:
  the builds of a pass share answers), and the same standing answers about the repository and the rules of the base,
  both of them and the very ones the build used (`standing.stood`, `whole`, `hubfacts.Used.current`), looked at again
  right before the facts are kept and with the time of then, not older than `hubfacts.REBUILD_S`, without a failed
  read. Never a build that judged an ignored row (`ignores.judged`): the task the row names may close, and no delivery
  says so.
- **No person holds the draft**, the head is no fork's and no release's, the rows of its heavy runs are judged
  (`carriable`) and the build asked for nobody's right to write, that of an approver or, while the comments decide, of
  the poster of a visual review: it may come or go without a delivery (`hubfacts.Used`). The facts of the others depend
  on more than the draft.
- **The merge commit has no word of its own**: GitHub may make another merge commit of the same head and base at the
  Ready. Neither the old nor the new one, also when they are the same, may have a check or a workflow run of its own:
  one that ended since the build moves nothing of the pull request, whose row knows only the checks of its head. The
  mirror answers this only once the ledger looked `mirrored.PROVEN_S` beyond the Ready, so right after it GitHub is
  asked for the check runs, the statuses and the workflow runs of each of the two.
- **No delivery of the head's checks was lost** as far as the ledger knows (`mirrored.doubtful`), asked before GitHub is
  and again right before the facts are kept: a lost failure that a newer pass of its name hides moves no row, and only
  a build asks GitHub for it. This holds also where the mirror proves nothing, for its own proof may fail for a reason
  that says nothing of the head.

The facts keep the time of their build (`built_at`): nothing but the pull request and its merge state was read again.
A pull request that goes back to draft is always built: who holds it is another fact.

After a Ready the hub wrote itself this way is only the fallback: the job that wrote it keeps the facts at once, from
GitHub's answer to the write and the hub's rows alone (`agent_hub.automerge.ownready`).
"""

from __future__ import annotations

import hashlib
import json
import threading
from collections import OrderedDict
from collections.abc import Mapping
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Any
from uuid import UUID

from psycopg.types.json import Jsonb

from agent_hub.automerge.rules import checks, draft_hold
from agent_hub.automerge.standing import Stood

DRAFTED_MAX = 4096
"""The most drafts remembered (`tests/platform/fixed_limits.json`), the least recently built dropped first."""
OWN_OPEN = "own_open"
"""The kept fact of a draft that only the hub's own statuses and displays keep its head from green, if anything does
(`checks.only_hub_statuses_open`). A draft has no merge state, so its build judges nothing by it; the hub's own Ready
reads GitHub's word `unstable` with it (`ownready`). No fact of a decision (`hubfacts.facts_of`)."""
Key = tuple[UUID, int]
Times = tuple[datetime, datetime]
"""The row's `changed_at` before and after the delivery of the Ready (`pulls.told.Told.readied`)."""
_SAME = (
    " f.repo_id = %(repo)s AND f.number = %(number)s AND p.state = 'open' AND NOT p.draft"
    " AND p.changed_at = %(after)s AND f.source_read_at >= %(before)s AND f.head_sha = p.head_sha"
    " AND f.base_ref = p.base AND f.failure IS NULL AND f.built_at = %(built)s AND f.built_at >= %(aged)s"
    " AND f.facts -> 'draft' = 'true'::jsonb"
)
_KEPT = "SELECT f.facts FROM hub.core_pull_facts f JOIN hub.core_pull p USING (repo_id, number) WHERE" + _SAME
_CARRY = (
    "UPDATE hub.core_pull_facts f SET facts = %(facts)s, merge_sha = %(merge)s, source_read_at = %(after)s"
    " FROM hub.core_pull p WHERE p.repo_id = f.repo_id AND p.number = f.number AND" + _SAME
)
"""Both by the keys of the two rows; the second asks everything of the first again, right at the write."""


@dataclass(frozen=True)
class Drafted:
    """What the kept build of a draft was built from, as far as a Ready does not change it."""

    inputs: str
    """What the build took from the hub's own tables and switches (`hubfacts._inputs`)."""
    pull: str
    """GitHub's answer of the pull request (`digest`)."""
    base: str
    tips: tuple[tuple[str, str], ...]
    """The base and the default branch, each with its proven tip (`standing.tips`)."""
    stood: Stood
    """The answers about the repository and the rules of `base` (`standing.stood`)."""
    merge: str | None
    """GitHub's merge commit, None when it named none."""
    built_at: datetime


class Drafts:
    """The remembered drafts of the process. Every method takes one lock and is called on any thread."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._kept: OrderedDict[Key, Drafted] = OrderedDict()

    def of(self, key: Key) -> Drafted | None:
        with self._lock:
            return self._kept.get(key)

    def keep(self, key: Key, drafted: Drafted | None) -> None:
        """Remember the newest build of `key`, or with None that it is no draft a Ready may carry."""
        with self._lock:
            self._kept.pop(key, None)
            if drafted is not None:
                self._kept[key] = drafted
                if len(self._kept) > DRAFTED_MAX:
                    self._kept.popitem(last=False)

    def renewed(self, key: Key, built: datetime, proven: datetime) -> None:
        """The kept facts built at `built` got the time `proven` without a build (`unchanged.renew`): what they were
        built from is still the same. A draft of another build stays as it is."""
        with self._lock:
            found = self._kept.get(key)
            if found is not None and found.built_at == built:
                self._kept[key] = replace(found, built_at=proven)

    def clear(self) -> None:
        with self._lock:
            self._kept.clear()


DRAFTS = Drafts()
"""The memory of the hub process, which the pull reader and the job `pulls.ready` share."""


def _of(value: object, *names: str) -> list[Any]:
    found = value if isinstance(value, Mapping) else {}
    return [found.get(name) for name in names]


def digest(pull: Mapping[str, Any]) -> str:
    """GitHub's answer of a pull request beside its draft, its merge state and its times, hashed: what a rule reads of
    it, which branch is the default one, and the counts that show a comment whose delivery has not arrived yet."""
    labels = pull.get("labels")
    said = [
        _of(pull, "state", "merged", "title", "body", "comments", "review_comments"),
        _of(pull, "commits", "changed_files", "additions", "deletions"),
        sorted(str(_of(label, "name")[0]) for label in labels) if isinstance(labels, list) else None,
        *(_of(pull.get(side), "ref", "sha") for side in ("head", "base")),
        _of(*_of(pull.get("base"), "repo"), "default_branch"),
    ]
    return hashlib.sha256(json.dumps(said, sort_keys=True).encode()).hexdigest()


def _params(key: Key, times: Times, drafted: Drafted, aged: datetime) -> dict[str, Any]:
    names = {"repo": key[0], "number": key[1], "built": drafted.built_at, "aged": aged}
    return {**names, "before": times[0], "after": times[1]}


def kept(connection: Any, key: Key, times: Times, drafted: Drafted, aged: datetime) -> dict[str, Any] | None:
    """The kept facts of the draft when nothing but its Ready was delivered since they knew the pull request (module
    docstring) and they were built since `aged`, else None."""
    row = connection.execute(_KEPT, _params(key, times, drafted, aged)).fetchone()
    return None if row is None else dict(row[0])


def carriable(facts: Mapping[str, Any], unread: tuple[str, ...], apart: tuple[str, ...]) -> bool:
    """Whether the draft alone changes these facts at a Ready: nobody holds it, every fact was read (`unread`: the facts
    that name one that was not), the rows of its heavy runs are judged, no approval counts and it is neither a fork's
    nor a release's (`apart`: the facts only these have)."""
    hold = facts.get("ready_hold")
    if facts.get("draft_hold") != "none" or not isinstance(hold, Mapping) or draft_hold.hold_for(hold) != "none":
        return False
    if checks.rows_state(facts) == "pending" or facts.get("approvals") != 0:
        return False
    return facts.get("fork") is False and not any(name in facts for name in (*unread, *apart))


def readied(facts: Mapping[str, Any], *, mergeable: bool) -> dict[str, Any]:
    """`facts` out of draft. Who made it ready was not read, so the fact names nobody and no newest event: the
    compensation of an unclear Ready (`prflow.ready`) waits for a build that names it, never for an older Ready."""
    hold = {name: value for name, value in dict(facts["ready_hold"]).items() if name != "ready"}
    rest = {name: value for name, value in facts.items() if name != OWN_OPEN}  # only a draft's facts say it
    return {**rest, "draft": False, "mergeable": mergeable, "ready_hold": {**hold, "newest": None}}


def carry(
    connection: Any,
    key: Key,
    times: Times,
    drafted: Drafted,
    *,
    aged: datetime,
    facts: Mapping[str, Any],
    merge: str | None,
) -> bool:
    """Keep `facts` for the state right after the Ready; False when anything changed since `kept`."""
    values = {**_params(key, times, drafted, aged), "facts": Jsonb(dict(facts)), "merge": merge}
    return bool(connection.execute(_CARRY, values).rowcount)
