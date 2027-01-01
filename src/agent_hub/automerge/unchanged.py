"""The pull requests whose facts would come out the same, so no build runs (ADR-2939 "Requests of a build").

A pull request is due when its row changed or its facts aged (`hubfacts`, "Due"). Much of what makes one due changes no
input of its facts: the reader's own re-read after a push to the base, a check that goes from queued to running, a
second webhook's copy of a delivery, and time itself. A whole build asked GitHub every time.

`UNCHANGED` remembers of each build what it was built from (`Seen`), and a due pull request with exactly the same inputs
keeps its facts (`renew`), without a build and without a request.

**The facts keep their true age** (`renew`). Nobody read a check, a review or a comment again, so the kept facts are not
of now: they are of the time until which the delivery ledger proves that the mirror missed nothing
(`mirrored.Mirrored.proven_at`), and never older than the build itself. Every rule that reads the age of the facts reads
that time: how long they may decide (`hubfacts.MAX_AGE_S`), and whether a check of the merge commit changed after them
(`agent_hub.merging.conditions`). Where the proof does not reach far enough to make aged facts fresh again
(`hubfacts.REBUILD_S`), the pull request is built.

**What a build is built from** (`hubfacts._covers`): the build notes each of its reads (`hubfacts.ASKS`), and it is
remembered only when every single one is of these kinds; one read of another kind - an approver's permission, for
example - and the next due time builds again:

- a list of the pull request, or the checks of its head or merge commit, that the mirror answered (`mirrored`): the same
  while the digests of the mirror's rows are (`Seen.digest`, `Seen.merged`);
- the list of the head's statuses with their creators and descriptions that the aggregate of the light checks reads at
  GitHub (`hubfacts._aggregate`, `hubfacts._stamped`): the same while the mirror proves every status of the head with
  its creator and its digest of them is (`Seen.digest`), since GitHub never changes a status but adds a new one;
- the pull request itself: the same while the mirror's row, the base's tip and the reader's word of a conflict are;
- a read whose SHAs fix its answer, and the files of the comparison of two SHAs;
- a file or directory of a branch: the same while the branch's proven tip is (`standing.tips`), which had settled when
  the build began (`standing.settled`);
- the repository and its branch rules: the same while the shared answers stand and are the same (`standing.stood`), so
  they are asked again as often as before.

**What is never remembered** (`hubfacts._seen`): a build that failed or left a fact unread, one in which a read failed,
and one whose answer of the pull request GitHub may still change without an event: it has not computed the merge, or
answers neither `clean` nor `dirty` for one that is no draft, or its answer is older than the mirror's row or was asked
within `standing.SETTLES_S` of the base's push.

**What a renewal asks besides** (`hubfacts._renew`): whether the hub's base merge covers the pull request by now, while
its kept facts are from before that and have no state of the base (`basestate.owed`). Then it is built once.

A whole build runs at least every `WHOLE_S` all the same. The memory is the process's: after a restart every pull
request is built once. No key of it decides anything: the facts, their age and what is due stay in the database.
"""

from __future__ import annotations

import threading
from collections import OrderedDict
from collections.abc import Mapping
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

from agent_hub.automerge import mirrored, standing

WHOLE_S = 3600
"""The longest a pull request's facts are renewed without a whole build."""
SEEN_MAX = 4096
"""The most pull requests remembered, the least recently built dropped first."""
FINAL = frozenset({"clean", "dirty"})
"""GitHub's words `mergeable_state` that no lagging rule or check changes later without a change of the inputs."""
WORDS = {True: "clean", False: "conflict"}
"""The reader's word of a conflict (`hub.core_pull.mergeable`) for GitHub's `mergeable`."""
Key = tuple[UUID, int]
_RENEW = (
    "UPDATE hub.core_pull_facts SET built_at = %(proven)s, source_read_at = %(read)s,"
    " proven_at = GREATEST(proven_at, %(mirror)s) WHERE repo_id = %(repo)s"
    " AND number = %(number)s AND head_sha = %(sha)s AND failure IS NULL AND built_at = %(built)s"
)
"""The kept facts of exactly the remembered build get the time they are proven for, by the key; none when another build
was kept since. `proven_at` is what the ledger proves alone, never the time of the build that a renewal keeps as well:
until then no lost delivery of a run hides (`hubfacts._proven_at`)."""


@dataclass(frozen=True)
class Seen:
    """What one build was built from (module docstring)."""

    inputs: str
    """What the build took from the hub's own tables and switches (`hubfacts._inputs`)."""
    digest: str
    """The mirror's rows of the pull request (`mirrored.Mirrored.digest`)."""
    sha: str
    merge: str | None
    """GitHub's merge commit, None when it named none."""
    merged: str | None
    """The digest of the merge commit's checks."""
    mergeable: bool
    tips: tuple[tuple[str, str], ...]
    """The branches the build read, its base among them, each with its proven tip."""
    base: str
    stood: standing.Stood
    built_at: datetime
    whole_at: datetime
    """When the last whole build was taken; `built_at` moves with the renewals, as far as they are proven."""
    finished: bool
    """The build found the pull request finished, so its links are decided after a renewal too."""

    def same(self, inputs: str, held: mirrored.Mirrored, tips: Mapping[str, str], now: datetime) -> bool:
        """Whether a build now would read exactly what this one read. Only while the mirror proves every list and the
        checks of the head: a check the reader knows and the mirror missed leaves the digest as it was."""
        return (
            held.whole
            and now - self.whole_at < timedelta(seconds=WHOLE_S)
            and (inputs, held.digest, held.sha) == (self.inputs, self.digest, self.sha)
            and all(tips.get(branch) == tip for branch, tip in self.tips)
            and (held.mergeable is None or held.mergeable == WORDS[self.mergeable])
            and standing.STANDING.stood(held.repo, self.base, now) == self.stood
            and merged_of(held, self.merge) == self.merged
        )


def merged_of(held: mirrored.Mirrored, merge: str | None) -> str | None:
    """The digest of the checks of GitHub's merge commit; None without one or while the mirror cannot say."""
    found = None if merge is None else held.merge_of(merge)
    return None if found is None else mirrored.checks_digest(found.checks)


def renew(
    connection: Any,
    key: Key,
    seen: Seen,
    now: datetime,
    source_read_at: datetime,
    *,
    proven_at: datetime,
    aged_s: float,
) -> datetime | None:
    """Keep the facts of `seen` for the reader's state `source_read_at`, with the time they are proven for (module
    docstring), which is the answer; None when they would be `aged_s` old even so, or are no longer that build's."""
    mirror = min(proven_at, now)
    proven = max(seen.built_at, mirror)
    if now - proven >= timedelta(seconds=aged_s):
        return None
    values = {"repo": key[0], "number": key[1], "sha": seen.sha, "built": seen.built_at, "mirror": mirror}
    done = connection.execute(_RENEW, {**values, "proven": proven, "read": source_read_at}).rowcount
    return proven if done else None


class Unchanged:
    """The remembered builds of the process. Every method takes one lock and is called on any thread."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._seen: OrderedDict[Key, Seen] = OrderedDict()

    def of(self, key: Key) -> Seen | None:
        with self._lock:
            return self._seen.get(key)

    def keep(self, key: Key, seen: Seen | None) -> None:
        """Remember the newest build of `key`, or with None that nothing is known of it."""
        with self._lock:
            self._seen.pop(key, None)
            if seen is not None:
                self._seen[key] = seen
                if len(self._seen) > SEEN_MAX:
                    self._seen.popitem(last=False)

    def renewed(self, key: Key, seen: Seen, proven: datetime) -> None:
        self.keep(key, replace(seen, built_at=proven))

    def clear(self) -> None:
        with self._lock:
            self._seen.clear()


UNCHANGED = Unchanged()
"""The memory of the hub process, which the pull reader and the job `pulls.ready` share."""
