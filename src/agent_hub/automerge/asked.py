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
  and whoever finds that the newest read got too old (`heads.expire`): `pulls.reader`, every second,
  `automerge.hubdecide`, the merge executor (`merging.executor`, through `owners.holds`) and the hub's Ready
  (`prflow.ready`), the last two with `after_commit` (`repos`, `every`).

What is a release pull request and which bases are refused are constants of the code, and so is the switch
`hub_self_merge` of a process: they change with a deployment. The job `coordinator.next_steps` works every open pull
request out again every few seconds (`agent_hub.coordinator.nextstore`): the safety net for an ask a restart lost, which
logs what it finds while nothing is asked for (`Asked.idle`) as a defect of the event path (E-105).

The set lives in the hub process only: the mirror process, which runs the reconciliation, the projector and the ledger
(ADR-4716), sends its asks to the hub (`relay`, `agent_hub.mirror.link`), at once as well; when their connection stands
again, the hub asks for every open pull request. Beyond `KEYS_MAX` keys the set becomes `EVERY` and `ENDED`, every open
and then every other pull request, so none is dropped: an ask for one pull request, of a delivery, of a read or of the
mirror, may concern one that ended, whose answer nothing else would store again. Where one of the keys named a release
(`RELEASED`), the key `RELEASES` comes before both: they alone would order no new decision for a release whose answer
its save stored already. Every function takes at most one lock and is called on any thread. This module imports no other
area, so each of them can ask.
"""

from __future__ import annotations

import threading
from collections import OrderedDict
from collections.abc import Callable, Collection, Iterable, Iterator
from contextlib import contextmanager
from uuid import UUID

from agent_hub.jobs import wake

JOB = "automerge.merge_after"
KEYS_MAX = 4096
"""The most keys kept (`tests/platform/fixed_limits.json`); beyond them all become `EVERY` and `ENDED`, those of a
release also `RELEASES`."""
EVERY, ORG, REPO, TASK, PULL, LINKED, MIRRORED = "every", "org", "repo", "task", "pull", "linked", "mirrored"
RELEASES, ENDED = "releases", "ended"
Key = tuple[str | int | UUID, ...]
"""What was asked for: one of the words above and what it names. `EVERY`, `ORG` and `REPO` are the open pull requests of
the hub, of an organization and of a repository (`hub.core_repo.id`); `TASK` those a task wrote to; `PULL`, `LINKED` and
`MIRRORED` one pull request, by the repository's ID, its name or its ID at GitHub, and the number. `RELEASES` are those
of every release the hub keeps, of one pull request or of a task, standing or taken back, open or not; `ENDED` are all
that are not open, or those after the ID it names: the pass takes one page of them at a time and asks for the rest again
(`mergestore`). Only an overrun asks for these two."""
RELEASED = frozenset({LINKED, TASK, RELEASES})
"""The asks of a changed release or of a new link to a task that may be released: each pull request of them is decided
again whether its answer changed or not. The save of a pull request's own release stored its answer already, and the
safety net may have stored those of a task's (`agent_hub.automerge.mergestore`)."""


class Asked:
    """The keys asked for, the oldest first, each with the organizations to tell even where no answer changed."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._keys: OrderedDict[Key, frozenset[UUID]] = OrderedDict()
        self._working = False
        """Whether a pass took an ask and has not come back for the next one."""

    def ask(self, key: Key, tell: Collection[UUID] = ()) -> None:
        """Keep `key` at the end, or where it waits already. The rest of the ended ones is part of all of them, so where
        an overrun asked for these meanwhile, it is no key of its own."""
        with self._lock:
            if key[0] == ENDED and (ENDED,) in self._keys:
                key = (ENDED,)
            self._keys[key] = self._keys.get(key, frozenset()) | frozenset(tell)
            if len(self._keys) > KEYS_MAX:
                orgs = frozenset[UUID]().union(*self._keys.values())
                released = any(kept[0] in RELEASED for kept in self._keys)
                self._keys.clear()
                if released:
                    self._keys[RELEASES,] = orgs
                self._keys[EVERY,] = orgs
                self._keys[ENDED,] = orgs  # the last: most of them, and nobody waits to merge one

    def take(self) -> tuple[Key, frozenset[UUID]] | None:
        """The oldest key, no longer kept: one asked for again meanwhile is worked out again. None without one."""
        with self._lock:
            self._working = bool(self._keys)
            return self._keys.popitem(last=False) if self._keys else None

    def idle(self) -> bool:
        """Whether nothing is asked for and no pass is at work on an ask: an answer that is out of date now is one no
        event asked for (`agent_hub.coordinator.nextstore.keep`)."""
        with self._lock:
            return not self._keys and not self._working

    def clear(self) -> None:
        with self._lock:
            self._keys.clear()
            self._working = False


ASKED = Asked()
"""The set of the hub process."""


Relay = Callable[[list[Key], Collection[UUID]], object]
_RELAY: list[Relay | None] = [None]


def relay(to: Relay | None) -> None:
    """In a process without the job `JOB` - the mirror process (`agent_hub.mirror.link`, ADR-4716) - every ask goes to
    the hub instead; None: this process's own."""
    _RELAY[0] = to


def ask(keys: Iterable[Key], tell: Collection[UUID] = ()) -> None:
    """After a commit: the stored answers of `keys` are worked out again at once, by the hub (`relay`)."""
    found, to = list(keys), _RELAY[0]
    if to is not None:
        if found:
            to(found, tell)
        return
    for key in found:
        ASKED.ask(key, tell)
    if found:
        wake(JOB)


def every() -> None:
    """After the commit of what may concern any open pull request of the hub."""
    ask([(EVERY,)])


def org(org_id: UUID | str, *, tell: bool = False) -> None:
    """After the commit of what concerns the open pull requests of an organization. `tell`: a setting the pages also
    show themselves changed, so the frame follows whether an answer changed or not."""
    ident = UUID(str(org_id))
    ask([(ORG, ident)], (ident,) if tell else ())


def repos(ids: Iterable[UUID]) -> None:
    """After the commit of what concerns the open pull requests of the core repositories `ids`."""
    ask([(REPO, ident) for ident in ids])


@contextmanager
def after_commit() -> Iterator[list[UUID]]:
    """Around a transaction whose statements may mark core repositories (`heads.expire`): they go into the list it
    gives, and once the transaction inside it committed their pull requests are asked for (`repos`). One that is rolled
    back asks for nothing."""
    marked: list[UUID] = []
    yield marked
    repos(marked)


def task(task_id: UUID, org_id: UUID) -> None:
    """After the commit of a task's release or of one taken back; its organization is told in any case."""
    ask([(TASK, task_id)], (org_id,))


def pulls(keys: Iterable[tuple[UUID, int]]) -> None:
    """After the commit of what concerns these pull requests, by the repository's ID and the number."""
    ask([(PULL, repo, number) for repo, number in keys])


def linked(repo: str, number: int) -> None:
    """After the commit of a task's link to the pull request or of its own release; its repository has this name."""
    ask([(LINKED, repo.lower(), number)])


def mirrored(keys: Iterable[tuple[int, int]]) -> None:
    """After the commit of the mirror's new rows of these pull requests, or of the merge it stored of them, by GitHub's
    ID of the repository. A merge changes no answer, but a merge request may wait for its commit
    (`mergestore._keep`)."""
    ask([(MIRRORED, repository, number) for repository, number in keys])
