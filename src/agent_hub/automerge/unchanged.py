"""The pull requests whose facts would come out the same, so no build runs (ADR-2939 "Requests of a build").

A pull request is due when its row changed or its facts aged (`hubfacts`, "Due"). Much of what makes one due changes no
input of its facts: the reader's own re-read after a push to the base, a check that goes from queued to running, a
second webhook's copy of a delivery, and time itself. A whole build asked GitHub every time.

`UNCHANGED` remembers of each build what it was built from (`Seen`), and a due pull request with exactly the same inputs
keeps its facts with a new time (`renew`), without a build and without a request.

**What a build is built from** (`hubfacts._covers`): the build notes each of its reads (`hubfacts.ASKS`), and it is
remembered only when every single one is of these kinds; one read of another kind - an approver's permission, for
example - and the next due time builds again:

- a list of the pull request, or the checks of its head or merge commit, that the mirror answered (`mirrored`): the same
  while the digests of the mirror's rows are (`Seen.digest`, `Seen.merged`);
- the pull request itself: the same while the mirror's row, the base's tip and the reader's word of a conflict are;
- a read whose SHAs fix its answer, and the files of the comparison of two SHAs;
- a file or directory of a branch: the same while the branch's proven tip is (`standing.tips`);
- the repository and its branch rules: the same while the shared answers stand and are the same (`standing.stood`), so
  they are asked again as often as before.

**What is never remembered** (`hubfacts._seen`): a build that failed or left a fact unread, one in which a read failed,
and one whose answer of the pull request GitHub may still change without an event: it has not computed the merge, or
answers neither `clean` nor `dirty` for one that is no draft, or its answer is older than the mirror's row or was asked
within `standing.SETTLES_S` of the base's push.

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
    "UPDATE hub.core_pull_facts SET built_at = %(now)s, source_read_at = %(read)s WHERE repo_id = %(repo)s"
    " AND number = %(number)s AND head_sha = %(sha)s AND failure IS NULL AND built_at = %(built)s"
    " AND built_at <= %(now)s"
)
"""The kept facts of exactly the remembered build get a new time, by the key; none when another build was kept since."""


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
    """When the last whole build was taken; `built_at` moves with every renewal."""
    finished: bool
    """The build found the pull request finished, so its links are decided after a renewal too."""

    def same(self, inputs: str, held: mirrored.Mirrored, tips: Mapping[str, str], now: datetime) -> bool:
        """Whether a build now would read exactly what this one read."""
        return (
            now - self.whole_at < timedelta(seconds=WHOLE_S)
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


def renew(connection: Any, key: Key, seen: Seen, now: datetime, source_read_at: datetime) -> bool:
    """Give the kept facts of `seen` the time `now`; False when they are no longer that build's."""
    values = {"repo": key[0], "number": key[1], "sha": seen.sha, "built": seen.built_at}
    return bool(connection.execute(_RENEW, {**values, "now": now, "read": source_read_at}).rowcount)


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

    def renewed(self, key: Key, seen: Seen, now: datetime) -> None:
        self.keep(key, replace(seen, built_at=now))

    def clear(self) -> None:
        with self._lock:
            self._seen.clear()


UNCHANGED = Unchanged()
"""The memory of the hub process, which the pull reader and the job `pulls.ready` share."""
