"""The pull requests whose stored answer "by which level Review 2 follows the merge" (`hub.core_pull_merge_after`) an
event may have changed, for the job `automerge.merge_after` (ADR-1153, amendment of 2026-12-30; KONZEPT E-101, E-105).

The page of a pull request reads a stored answer. Whoever writes an input of it asks here after the commit, which wakes
the job (`JOB`); the job stores the answers anew in bounded pages, outside every request, and tells the browsers after
its commit (`agent_hub.automerge.mergestore`). Every input and who asks for it:

- the setting of the repository and base, the persons whose pull requests the hub merges at once, and the release of a
  task: `automerge.routes` (`org`, `task`); the release of one pull request is stored with its save, and asked for as
  well, so that a pass that read before the save never has the last word (`linked`);
- a new pull request, its base, whether it is a release, its state and head: the delivery (`pulls.handoff.enqueue`)
  and the reader (`pulls.reader.Reader.read_pull`), both `pulls`;
- a task's verified link: `contexts.routes.post_pr_involvement` (`linked`);
- which repositories are core repositories: `pulls.sync` (`org`);
- for the setting `pulls: admins`, whose work the head is. The role of a person: `orgs.routes` (`org`). Their own GitHub
  account: `personacts.routes` (`every`). The author GitHub names: `ghmirror.projector` (`mirrored`, after a rebuild
  `every`). The recorded pushes and the reads of the default branch: `heads.decide_again`, `pulls.reader`. The signs
  against them: `pulls.handoff.enqueue` for a delivery, `deliveryledger.ledger` for one GitHub lists and the hub misses,
  and `pulls.reader`, every second, and `automerge.hubdecide` where the newest read got too old (`repos`, `every`).
  That age is no event but time that passed: where the merge executor or the Ready finds it within that second, inside
  its own transaction (`owners.holds`, `prflow.ready`), the safety net below stores the answer.

What is a release pull request and which bases are refused are constants of the code, and so is the switch
`hub_self_merge` of a process: they change with a deployment. The job `coordinator.next_steps` works every open pull
request out again every few seconds (`agent_hub.coordinator.nextstore`): the safety net for an ask a restart lost.

The set lives in the hub process only. Beyond `KEYS_MAX` keys it becomes the one key `EVERY`, so none is dropped. Every
function takes one lock and is called on any thread. This module imports no other area, so each of them can ask.
"""

from __future__ import annotations

import threading
from collections import OrderedDict
from collections.abc import Collection, Iterable
from uuid import UUID

from agent_hub.jobs import wake

JOB = "automerge.merge_after"
KEYS_MAX = 4096
"""The most keys kept (`tests/platform/fixed_limits.json`); beyond them all become `EVERY`."""
EVERY, ORG, REPO, TASK, PULL, LINKED, MIRRORED = "every", "org", "repo", "task", "pull", "linked", "mirrored"
Key = tuple[str | int | UUID, ...]
"""What was asked for: one of the words above and what it names. `EVERY`, `ORG` and `REPO` are the open pull requests of
the hub, of an organization and of a repository (`hub.core_repo.id`); `TASK` those a task wrote to; `PULL`, `LINKED` and
`MIRRORED` one pull request, by the repository's ID, its name or its ID at GitHub, and the number."""


class Asked:
    """The keys asked for, the oldest first, each with the organizations to tell even where no answer changed."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._keys: OrderedDict[Key, frozenset[UUID]] = OrderedDict()

    def ask(self, key: Key, tell: Collection[UUID] = ()) -> None:
        with self._lock:
            self._keys[key] = self._keys.get(key, frozenset()) | frozenset(tell)
            if len(self._keys) > KEYS_MAX:
                orgs = frozenset[UUID]().union(*self._keys.values())
                self._keys.clear()
                self._keys[EVERY,] = orgs

    def take(self) -> tuple[Key, frozenset[UUID]] | None:
        """The oldest key, no longer kept: one asked for again meanwhile is worked out again. None without one."""
        with self._lock:
            return self._keys.popitem(last=False) if self._keys else None

    def clear(self) -> None:
        with self._lock:
            self._keys.clear()


ASKED = Asked()
"""The set of the hub process."""


def _ask(keys: Iterable[Key], tell: Collection[UUID] = ()) -> None:
    found = list(keys)
    for key in found:
        ASKED.ask(key, tell)
    if found:
        wake(JOB)


def every() -> None:
    """After the commit of what may concern any open pull request of the hub."""
    _ask([(EVERY,)])


def org(org_id: UUID | str, *, tell: bool = False) -> None:
    """After the commit of what concerns the open pull requests of an organization. `tell`: a setting the pages also
    show themselves changed, so the frame follows whether an answer changed or not."""
    ident = UUID(str(org_id))
    _ask([(ORG, ident)], (ident,) if tell else ())


def repos(ids: Iterable[UUID]) -> None:
    """After the commit of what concerns the open pull requests of the core repositories `ids`."""
    _ask([(REPO, ident) for ident in ids])


def task(task_id: UUID, org_id: UUID) -> None:
    """After the commit of a task's release or of one taken back; its organization is told in any case."""
    _ask([(TASK, task_id)], (org_id,))


def pulls(keys: Iterable[tuple[UUID, int]]) -> None:
    """After the commit of what concerns these pull requests, by the repository's ID and the number."""
    _ask([(PULL, repo, number) for repo, number in keys])


def linked(repo: str, number: int) -> None:
    """After the commit of a task's link to the pull request or of its own release; its repository has this name."""
    _ask([(LINKED, repo.lower(), number)])


def mirrored(keys: Iterable[tuple[int, int]]) -> None:
    """After the commit of the mirror's new rows of these pull requests, by GitHub's ID of the repository."""
    _ask([(MIRRORED, repository, number) for repository, number in keys])
