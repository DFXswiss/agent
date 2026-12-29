"""GraphQL batch reads of the background rounds over many pull requests (ADR-809 section 3).

The central conflict watch (`watch.run_once`; until ADR-1316 P9a also the branch keeper) reads every pull request it
holds and does not get from the hub once per tick, and one the hub serves while the hub asks for its title and text
(`watch._hub_text`): the pull request itself (`GET /pulls/{n}`, read again after 1 s and 2
s while GitHub computes `mergeable`) and the tips of its base and head branch (`GET /git/ref/heads/{b}`). ADR-370 made a
read of something that did not change free (`304`), but in an active repository the base moves with every merge, and
then every pull request costs its reads on the `core` quota again - ten pull requests on one base, ten times the same
moves.

**One query per round, repository and key.** A round names the pull requests it holds first (`Batch.want`, set as
`ROUND` around the round's work). The first read of a pull request or branch of a repository in the round
(`pulls.read_pull`, `merge_base._tip`) sends one GraphQL query (`query`, at most `MAX_PULLS` pull requests per
query) for every wanted pull request of that repository: state, merged, mergeable, the head's branch, commit and
repository, the base's branch and commit and the tips of both branches. GitHub counts it against its own `graphql`
budget of 5 000 points an hour (one point for such a query), not against `core`; the budget scheduler admits it in
the lane of its type of work (`GitHubClient.graphql_read`: a query is a read, never a write). Every other read of the
round about the same repository is answered from it without a request.

**Who gets an answer.** Answers are kept per round by the key of the client's kept answers (`GitHubClient.cache_key`:
the token's digest, or the installation key of an App's tokens, ADR-809 section 1) and the repository: only a client
of the same key gets them, as for the response cache (ADR-370 section 2). A write of the daemon to the repository
after the query (`quota.ResponseCache.generation`) ends them: every later read of the round asks with REST again.

**REST stays the fallback.** Nothing is given from the batch - the caller reads with REST as before - when: no round
is running; the query failed (any GitHub failure, a refusal of the budget scheduler or a used-up `graphql` budget
included - `GitHubClient.graphql_try` waits for none and leaves no wait in the step's note, ADR-1052 section 6 - or an
answer outside the form); GitHub answered the repository or a pull request with an error or `null` (not found, not
accessible to the token); or a branch is not the base or head branch of a wanted pull request of the repository.

**`mergeable` while GitHub computes it** (ADR-1052 section 3). After a move of the base GitHub has not computed
`mergeable` of the open pull requests yet (`UNKNOWN`); the query has started it. A caller that reads `mergeable`
(`settled`) - the conflict watch - then gets it as a REST read would: the round asks the query again for the
repository's open pull requests whose `mergeable` is unknown after each of the delays its caller reads again after
(`pulls.REREAD_DELAYS`: 1 s and another 2 s; once per repository and key for every caller, `Batch.settle`), and passes
on an answer that is still unknown after that as `null`, as REST does after its third read. Before, each such pull
request was read again with REST, up to three counted `core` requests per pull request and move of the base. A failure
of such a query leaves those pull requests to REST.

**A reader of the title and text** (`text`, the watch's read of a pull request whose title and text the hub asks for,
`watch._hub_text`) gets the entry only when it holds what `GET /pulls/{n}` would give that judgement: the entry holds
the title, the text and the changed file count, each in its form (`textual`), and its author is a user or a bot
(`AUTHORS`: `rest` names every other kind a `User`, which REST names as it is). Otherwise that reader reads with REST as
before. While the merge state is `UNKNOWN`, GraphQL answers a new head's `changedFiles` as 0, which REST's
`changed_files` is not: such an entry carries `changed_files` None, "not counted yet" (ADR-2032 S11). Head, base, title,
text and author are GitHub's all the same, and they alone say whether the text was judged before; only a judgement that
needs the count reads it (`pulls.read_counted`: the query asked again until GitHub settled the merge state, then REST).
The body is taken as GraphQL answers it, which is REST's `body` field, with an empty text `""` given as `null` as REST
gives it (`rest`). Such a reader names its pull request only once its identity is picked and its client exists (`want`):
the number is kept for that client's key and repository alone (`Batch.keyed`), so only that key's query asks for it, and
a reader whose identity is ruled out names nothing. The links of a round run a few at a time, so most numbers are named
after that key's first query was sent: the first reader of such a number sends the query again for every number named
since and not asked yet, one at a time per key and repository (`Batch.late`, ADR-2032 S11), and only a number whose
query failed is read with REST.
"""

from __future__ import annotations

import asyncio
import copy
import re
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any

from agent_runner.github import gitobj
from agent_runner.github.client import GitHubClient, GitHubError
from agent_runner.operations.rules import branch_valid

MAX_PULLS = 50
"""Pull requests per query; a repository with more wanted ones gets one query per `MAX_PULLS`."""
NAME = "BackgroundPulls"
"""The operation name of the query (the GitHub double answers it by this name)."""
FIELDS = (
    "number state merged mergeable headRefName headRefOid headRepository { nameWithOwner databaseId }"
    " headRef { target { oid } } baseRefName baseRefOid baseRef { target { oid } }"
    " title body changedFiles author { __typename }"
)
"""What each pull request of the query reads: exactly what the conflict watch's rounds read of it (the title,
text, changed file count and author's kind for the watch's judgement of the text, `watch._text_round`)."""
STATES = {"OPEN": ("open", False), "CLOSED": ("closed", False), "MERGED": ("closed", True)}
MERGEABLE = {"MERGEABLE": True, "CONFLICTING": False, "UNKNOWN": None}
AUTHORS = frozenset({"User", "Bot"})
"""The author kinds (`author.__typename`) whose entry a reader of the title and text gets (`pull`, `text`): the two that
`rest` names as REST does."""
REPO_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")


def query(count: int) -> str:
    """The query of `count` pull requests of one repository (`$owner`, `$name`, `$n0` ... `$n<count-1>`)."""
    numbers = "".join(f", $n{index}: Int!" for index in range(count))
    pulls = " ".join(f"p{index}: pullRequest(number: $n{index}) {{ {FIELDS} }}" for index in range(count))
    head = f"query {NAME}($owner: String!, $name: String!{numbers})"
    return f"{head} {{ repository(owner: $owner, name: $name) {{ {pulls} }} }}"


@dataclass
class Facts:
    """What one query told of a repository: the pull requests in the form of `GET /pulls/{n}` that their callers read
    (`rest`), whether GitHub had settled `mergeable` for each, the tips of their branches, and the repository's write
    generation when the query was sent."""

    generation: int
    pulls: dict[int, dict[str, Any]] = field(default_factory=dict)
    settled: dict[int, bool] = field(default_factory=dict)
    refs: dict[str, str] = field(default_factory=dict)
    kinds: dict[int, str | None] = field(default_factory=dict)
    """The author's kind GitHub named per pull request (`author.__typename`; None without an author or a name)."""
    numbers: set[int] = field(default_factory=set)
    """The pull requests a query of the round asked for, answered or not: none is asked for twice (`Batch.late`)."""
    asked: bool = False
    """The query asked again for the pull requests GitHub had not settled (`Batch.settle`): what is still unknown is
    passed on as `null`, as REST does after its last read."""


def _oid(value: object) -> str | None:
    return value if isinstance(value, str) and gitobj.OID_RE.fullmatch(value) else None


def _target(value: object) -> str | None:
    """The commit a ref's `target` names, None for a ref GitHub did not answer (deleted)."""
    target = value.get("target") if isinstance(value, dict) else None
    return _oid(target.get("oid")) if isinstance(target, dict) else None


def kind_of(node: object) -> str | None:
    """The author's kind of a pull request of the answer (`author.__typename`), None without an author or a name."""
    author = node.get("author") if isinstance(node, dict) else None
    kind = author.get("__typename") if isinstance(author, dict) else None
    return kind if isinstance(kind, str) else None


def textual(pull: dict[str, Any]) -> bool:
    """Whether an entry (`rest`) holds all a reader of the title and text judges, each in the form `GET /pulls/{n}`
    gives it: the title, the text (an empty one as `null`) and a changed file count that is a whole number of 0 or
    more; `rest` adds each only when GitHub answered it so, and a part that is missing never counts as read."""
    title, changed = pull.get("title"), pull.get("changed_files")
    body_ok = "body" in pull and (pull["body"] is None or isinstance(pull["body"], str))
    count_ok = isinstance(changed, int) and not isinstance(changed, bool) and changed >= 0
    return isinstance(title, str) and body_ok and count_ok


def rest(repo: str, node: object) -> tuple[dict[str, Any], bool, dict[str, str]] | None:
    """A pull request of `repo` in the answer in the form of `GET /pulls/{n}` (`state`, `merged`, `mergeable`,
    `mergeable_state` `dirty` of a conflict, `head` and `base` with `ref`, `sha` and the head's `repo` with its
    `full_name` and, where GitHub names it, its `id`), whether
    `mergeable` is settled, and the tips of its branches in `repo` (the head's only when the head is a branch of `repo`,
    not of a fork); None for a node outside that form."""
    if not isinstance(node, dict):
        return None
    state, mergeable = STATES.get(str(node.get("state"))), node.get("mergeable")
    head_ref, base_ref = node.get("headRefName"), node.get("baseRefName")
    head_sha, base_sha = _oid(node.get("headRefOid")), _oid(node.get("baseRefOid"))
    number = node.get("number")
    if (
        state is None
        or mergeable not in MERGEABLE
        or not isinstance(number, int)
        or isinstance(number, bool)
        or not branch_valid(head_ref)
        or not branch_valid(base_ref)
        or head_sha is None
        or base_sha is None
    ):
        return None
    head_repo = node.get("headRepository")
    name = head_repo.get("nameWithOwner") if isinstance(head_repo, dict) else None
    if head_repo is not None and not (isinstance(name, str) and REPO_RE.fullmatch(name)):
        return None
    # GitHub's ID of the repository of the head as REST names it (`head.repo.id`, `pulls.head_repo`), where it names one
    named = head_repo.get("databaseId") if isinstance(head_repo, dict) else None
    if not isinstance(named, int) or isinstance(named, bool) or named < 1:
        named = None
    source = None if name is None else {"full_name": name} if named is None else {"full_name": name, "id": named}
    pull: dict[str, Any] = {
        "number": number,
        "state": state[0],
        "merged": state[1],
        "mergeable": MERGEABLE[mergeable],
        "head": {"ref": head_ref, "sha": head_sha, "repo": source},
        "base": {"ref": base_ref, "sha": base_sha},
    }
    if mergeable == "CONFLICTING":
        pull["mergeable_state"] = "dirty"
    title, body, changed = node.get("title"), node.get("body"), node.get("changedFiles")
    if isinstance(title, str) and (body is None or isinstance(body, str)) and "body" in node:
        # the text as `GET /pulls/{n}` gives it (an empty text is null there), for the watch's judgement of it
        author = node.get("author")
        kind = author.get("__typename") if isinstance(author, dict) else None
        pull.update(title=title, body=body or None, user={"type": "Bot" if kind == "Bot" else "User"})
        if isinstance(changed, int) and not isinstance(changed, bool):
            pull["changed_files"] = changed
    refs: dict[str, str] = {}
    base_tip = _target(node.get("baseRef"))
    if base_tip is not None:
        refs[str(base_ref)] = base_tip
    head_tip = _target(node.get("headRef"))
    if head_tip is not None and isinstance(name, str) and name.lower() == repo.lower():
        refs[str(head_ref)] = head_tip  # a fork's branch of the same name is another branch
    return pull, mergeable != "UNKNOWN", refs


@dataclass
class Batch:
    """The pull requests one round holds and what the queries of the round told (module docstring)."""

    wanted: dict[str, set[int]] = field(default_factory=dict)
    """Repository (lower case) -> numbers of its wanted pull requests."""
    keyed: dict[tuple[str, str], set[int]] = field(default_factory=dict)
    """(key, repository in lower case) -> numbers a reader of that key named once its identity was picked (`want`):
    only the query of that key asks for them."""
    loads: dict[tuple[str, str], asyncio.Future[Facts | None]] = field(default_factory=dict)
    settles: dict[tuple[str, str], asyncio.Future[bool]] = field(default_factory=dict)
    """The asks again of a repository and key for the pull requests GitHub had not settled (`settle`)."""
    locks: dict[tuple[str, str], asyncio.Lock] = field(default_factory=dict)
    """One query at a time for the numbers of a key and repository named after its first query (`late`)."""
    queries: int = 0
    """The queries the round sent (the monitoring of the meter counts them too, as `POST /graphql`)."""

    def want(self, repo: str, number: int) -> None:
        """Name a pull request the round will read (before the round's work starts)."""
        if REPO_RE.fullmatch(repo):
            self.wanted.setdefault(repo.lower(), set()).add(number)

    def want_for(self, key: str, repo: str, number: int) -> None:
        """Name a pull request the query of `key` alone reads (`want`)."""
        if key and REPO_RE.fullmatch(repo):
            self.keyed.setdefault((key, repo.lower()), set()).add(number)

    async def facts(self, client: GitHubClient, repo: str, number: int | None = None) -> Facts | None:
        """What the round's query told of `repo` for the client's key, the query sent now when it is the first read, and
        again for `number` when it was named after that (`late`); None when there is nothing to give (module docstring,
        "REST stays the fallback")."""
        lower = repo.lower()
        if not client.cache_key:
            return None
        key = (client.cache_key, lower)
        if lower not in self.wanted and key not in self.keyed:
            return None
        running = self.loads.get(key)
        if running is None:
            running = asyncio.get_running_loop().create_future()
            self.loads[key] = running
            found: Facts | None = None
            try:
                found = await self._load(client, repo)
            finally:
                running.set_result(found)
        found = await asyncio.shield(running)
        if found is not None and number is not None and number not in found.numbers:
            await self.late(client, repo, found)
        if found is None or client.cache.generation(f"/repos/{lower}") != found.generation:
            return None  # a write of this daemon to the repository since the query: REST again
        return found

    def _named(self, client: GitHubClient, repo: str) -> set[int]:
        """The numbers the query of the client's key asks for: those of the repository and those of the key alone."""
        lower = repo.lower()
        return self.wanted.get(lower, set()) | self.keyed.get((client.cache_key, lower), set())

    async def _load(self, client: GitHubClient, repo: str) -> Facts | None:
        found = Facts(client.cache.generation(f"/repos/{repo.lower()}"))
        found.numbers |= self._named(client, repo)
        return found if await self._ask(client, repo, sorted(found.numbers), found) else None

    async def late(self, client: GitHubClient, repo: str, found: Facts) -> None:
        """Ask the query for the numbers named after the ones `found` holds were asked for, all of them in one query and
        one query at a time (module docstring); a number whose query failed is not in `found`: REST."""
        async with self.locks.setdefault((client.cache_key, repo.lower()), asyncio.Lock()):
            numbers = self._named(client, repo) - found.numbers
            await self._ask(client, repo, sorted(numbers), found)  # sends nothing for no number
            found.numbers |= numbers  # only now: a reader that finds its number here takes the answer at once

    async def _ask(self, client: GitHubClient, repo: str, numbers: list[int], found: Facts) -> bool:
        """Ask the query for `numbers` of `repo` and keep what it answered in `found`; False when a query failed."""
        owner, name = repo.split("/", 1)
        for start in range(0, len(numbers), MAX_PULLS):
            part = numbers[start : start + MAX_PULLS]
            variables: dict[str, object] = {"owner": owner, "name": name}
            variables |= {f"n{index}": number for index, number in enumerate(part)}
            self.queries += 1
            try:
                data, _errors = await client.graphql_try(query(len(part)), variables)
            except GitHubError:
                return False  # any failure, the scheduler's refusal included: REST for the whole repository
            repository = data.get("repository") if isinstance(data, dict) else None
            if not isinstance(repository, dict):
                return False  # GitHub does not show this repository to the token: REST, which names the refusal
            for index, number in enumerate(part):
                node = repository.get(f"p{index}")
                answered = rest(repo, node)
                if answered is None or answered[0]["number"] != number:
                    continue  # an error or `null` for this pull request (not found): REST names it
                pull, settled, refs = answered
                found.pulls[number], found.settled[number] = pull, settled
                found.kinds[number] = kind_of(node)
                for ref, oid in refs.items():
                    found.refs.setdefault(ref, oid)
        return True

    async def settle(self, client: GitHubClient, repo: str, found: Facts, delays: tuple[float, ...]) -> Facts | None:
        """`found` after the query asked again, after each of `delays`, for the open pull requests whose `mergeable`
        GitHub had not settled (module docstring, "`mergeable` while GitHub computes it"): once per repository and key,
        every other caller waits for it; None when such a query failed (REST for those pull requests)."""
        key = (client.cache_key, repo.lower())
        running = self.settles.get(key)
        if running is None:
            running = asyncio.get_running_loop().create_future()
            self.settles[key] = running
            done = False
            try:
                done = await self._settle(client, repo, found, delays)
            finally:
                running.set_result(done)
        return found if await asyncio.shield(running) else None

    async def _settle(self, client: GitHubClient, repo: str, found: Facts, delays: tuple[float, ...]) -> bool:
        for delay in delays:
            open_ = [n for n, pull in sorted(found.pulls.items()) if pull["state"] == "open" and not found.settled[n]]
            if not open_:
                break
            await client.sleep(delay)
            if not await self._ask(client, repo, open_, found):
                return False
        found.asked = True
        return True


ROUND: ContextVar[Batch | None] = ContextVar("github_pull_batch", default=None)
"""The batch of the running background round (`running`); None outside one: every read goes to REST."""


@contextmanager
def running(batch: Batch) -> Iterator[Batch]:
    """Let the reads of the block (and of the tasks it starts) use `batch`."""
    token = ROUND.set(batch)
    try:
        yield batch
    finally:
        ROUND.reset(token)


def want(client: GitHubClient, repo: str, number: int) -> None:
    """Name a pull request of a reader whose identity is picked and whose client exists to the round's query of that
    client's key alone (`Batch.want_for`, module docstring); nothing outside a round."""
    batch = ROUND.get()
    if batch is not None:
        batch.want_for(client.cache_key, repo, number)


def _judgeable(found: Facts, number: int) -> bool:
    """Whether the entry of `number` holds what `GET /pulls/{n}` gives a reader of the title and text (module
    docstring, "A reader of the title and text"): the title, the text and the changed file count are there in their
    form (`textual`), and `rest` named the author's kind as REST does (`AUTHORS`)."""
    return textual(found.pulls[number]) and found.kinds.get(number) in AUTHORS


async def pull(
    client: GitHubClient,
    repo: str,
    number: int,
    *,
    settled: bool = True,
    delays: tuple[float, ...] = (),
    text: bool = False,
) -> dict[str, Any] | None:
    """The pull request from the round's batch in the form of `GET /pulls/{n}` (a copy of its own), None when the
    caller reads it with REST (module docstring); `settled`: the caller reads `mergeable`, so for an open pull request
    whose `mergeable` GitHub had not settled the query is asked again first, after each of `delays` (`Batch.settle`);
    `text`: the caller judges the title and text, so an entry that lacks a part of the text (`textual`) or whose author
    is of another kind than `AUTHORS` is not given, and one whose `mergeable` GitHub had not settled has
    `changed_files` None (module docstring, "A reader of the title and text")."""
    batch = ROUND.get()
    found = None if batch is None else await batch.facts(client, repo, number)
    if batch is None or found is None or number not in found.pulls:
        return None
    if text and not _judgeable(found, number):
        return None  # not what `GET /pulls/{n}` gives the judgement of the text: REST, as before
    if settled and found.pulls[number]["state"] == "open" and not found.settled[number] and not found.asked:
        if await batch.settle(client, repo, found, delays) is None:
            return None  # the query failed: REST, which reads it again until GitHub settled it
        if client.cache.generation(f"/repos/{repo.lower()}") != found.generation:
            return None  # a write of this daemon to the repository meanwhile: REST again
    answer = copy.deepcopy(found.pulls[number])
    if text and not found.settled[number]:
        answer["changed_files"] = None  # GitHub has not counted the files of this head yet
    client.count("graphql", "POST /graphql", "batched")
    return answer


async def ref(client: GitHubClient, repo: str, branch: str) -> str | None:
    """The tip of `branch` of `repo` from the round's batch, None when the caller reads it with REST (module
    docstring)."""
    batch = ROUND.get()
    found = None if batch is None else await batch.facts(client, repo)
    if found is None or branch not in found.refs:
        return None
    client.count("graphql", "POST /graphql", "batched")
    return found.refs[branch]
