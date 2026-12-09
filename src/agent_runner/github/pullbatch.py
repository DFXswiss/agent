"""GraphQL batch reads of the background rounds over many pull requests (ADR-809 section 3).

The branch keeper (`keeper.run_once`) and the central conflict watch (`watch.run_once`) read every pull request they
hold once per tick: the pull request itself (`GET /pulls/{n}`, read again after 1 s and 2 s while GitHub computes
`mergeable`) and the tips of its base and head branch (`GET /git/ref/heads/{b}`). ADR-370 made a read of something
that did not change free (`304`), but in an active repository the base moves with every merge, and then every pull
request costs its reads on the `core` quota again - ten pull requests on one base, ten times the same moves.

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
is running; the query failed (any GitHub failure, a refusal of the budget scheduler included, or an answer outside the
form); GitHub answered the repository or a pull request with an error or `null` (not found, not accessible to the
token); a pull request's `mergeable` is still `UNKNOWN` for a caller that reads it (`settled`); or a branch is not the
base or head branch of a wanted pull request of the repository.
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
    "number state merged mergeable headRefName headRefOid headRepository { nameWithOwner }"
    " headRef { target { oid } } baseRefName baseRefOid baseRef { target { oid } }"
)
"""What each pull request of the query reads: exactly what the keeper's and the watch's rounds read of it."""
STATES = {"OPEN": ("open", False), "CLOSED": ("closed", False), "MERGED": ("closed", True)}
MERGEABLE = {"MERGEABLE": True, "CONFLICTING": False, "UNKNOWN": None}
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


def _oid(value: object) -> str | None:
    return value if isinstance(value, str) and gitobj.OID_RE.fullmatch(value) else None


def _target(value: object) -> str | None:
    """The commit a ref's `target` names, None for a ref GitHub did not answer (deleted)."""
    target = value.get("target") if isinstance(value, dict) else None
    return _oid(target.get("oid")) if isinstance(target, dict) else None


def rest(repo: str, node: object) -> tuple[dict[str, Any], bool, dict[str, str]] | None:
    """A pull request of `repo` in the answer in the form of `GET /pulls/{n}` (`state`, `merged`, `mergeable`,
    `mergeable_state` `dirty` of a conflict, `head` and `base` with `ref`, `sha` and the head's `repo`), whether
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
    pull: dict[str, Any] = {
        "number": number,
        "state": state[0],
        "merged": state[1],
        "mergeable": MERGEABLE[mergeable],
        "head": {"ref": head_ref, "sha": head_sha, "repo": None if name is None else {"full_name": name}},
        "base": {"ref": base_ref, "sha": base_sha},
    }
    if mergeable == "CONFLICTING":
        pull["mergeable_state"] = "dirty"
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
    loads: dict[tuple[str, str], asyncio.Future[Facts | None]] = field(default_factory=dict)
    queries: int = 0
    """The queries the round sent (the monitoring of the meter counts them too, as `POST /graphql`)."""

    def want(self, repo: str, number: int) -> None:
        """Name a pull request the round will read (before the round's work starts)."""
        if REPO_RE.fullmatch(repo):
            self.wanted.setdefault(repo.lower(), set()).add(number)

    async def facts(self, client: GitHubClient, repo: str) -> Facts | None:
        """What the round's query told of `repo` for the client's key, the query sent now when it is the first read;
        None when there is nothing to give (module docstring, "REST stays the fallback")."""
        lower = repo.lower()
        if lower not in self.wanted or not client.cache_key:
            return None
        key = (client.cache_key, lower)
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
        if found is None or client.cache.generation(f"/repos/{lower}") != found.generation:
            return None  # a write of this daemon to the repository since the query: REST again
        return found

    async def _load(self, client: GitHubClient, repo: str) -> Facts | None:
        owner, name = repo.split("/", 1)
        numbers = sorted(self.wanted[repo.lower()])
        found = Facts(client.cache.generation(f"/repos/{repo.lower()}"))
        for start in range(0, len(numbers), MAX_PULLS):
            part = numbers[start : start + MAX_PULLS]
            variables: dict[str, object] = {"owner": owner, "name": name}
            variables |= {f"n{index}": number for index, number in enumerate(part)}
            self.queries += 1
            try:
                data, _errors = await client.graphql_read(query(len(part)), variables)
            except GitHubError:
                return None  # any failure, the scheduler's refusal included: REST for the whole repository
            repository = data.get("repository") if isinstance(data, dict) else None
            if not isinstance(repository, dict):
                return None  # GitHub does not show this repository to the token: REST, which names the refusal
            for index, number in enumerate(part):
                answered = rest(repo, repository.get(f"p{index}"))
                if answered is None or answered[0]["number"] != number:
                    continue  # an error or `null` for this pull request (not found): REST names it
                pull, settled, refs = answered
                found.pulls[number], found.settled[number] = pull, settled
                for ref, oid in refs.items():
                    found.refs.setdefault(ref, oid)
        return found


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


async def pull(client: GitHubClient, repo: str, number: int, *, settled: bool = True) -> dict[str, Any] | None:
    """The pull request from the round's batch in the form of `GET /pulls/{n}` (a copy of its own), None when the
    caller reads it with REST (module docstring); `settled`: the caller reads `mergeable`, so an open pull request whose
    `mergeable` GitHub had not settled is read with REST (which reads it again until it is)."""
    batch = ROUND.get()
    found = None if batch is None else await batch.facts(client, repo)
    if found is None or number not in found.pulls:
        return None
    answer = found.pulls[number]
    if settled and answer["state"] == "open" and not found.settled[number]:
        return None
    client.meter.count("POST /graphql", "batched")
    return copy.deepcopy(answer)


async def ref(client: GitHubClient, repo: str, branch: str) -> str | None:
    """The tip of `branch` of `repo` from the round's batch, None when the caller reads it with REST (module
    docstring)."""
    batch = ROUND.get()
    found = None if batch is None else await batch.facts(client, repo)
    if found is None or branch not in found.refs:
        return None
    client.meter.count("POST /graphql", "batched")
    return found.refs[branch]
