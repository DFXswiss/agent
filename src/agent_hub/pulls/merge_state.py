"""The batched merge state read of the pull reader (ADR-2032 package S6a, switch `pull_merge_state_batched`).

A pull request the dirty queue holds only because a push moved its base (reason `base_moved`) or because GitHub still
computed its merge state (reason `mergeable`, the retries of `reader.MERGEABLE_DELAYS`) needs nothing of the full `Pull`
query (H-11 of docs/platform/github-request-inventory/hub.md) but GitHub's merge state of its current head. While the
switch is on, the reader (`agent_hub.pulls.reader.Reader._read_queue`) takes such keys out of the pass's keys first:

- **Batches** (`batches`): the keys whose reasons are only those two (`MERGE_ONLY`), grouped by repository in the order
  the queue gave them, at most `PULLS_MAX` per batch. A key a reconciliation still waits for (`reader.Reconciling`) is
  never batched: only its full read completes that reconciliation. The reader batches only while the switch
  `records_decide` is on, and only for a repository with an entry of `core_repos.json`, where the review records
  decide the reviews and a review comment edited at GitHub decides nothing (`store.recorded_runs`); every other key
  keeps the full read, which parses the current comments. A batch names one repository only, so one query
  never asks two repositories, and the reader's client reads it within the scope of the installation it reads that
  repository with (`agent_hub.github_access`, ADR-1778), as every other read of the reader.
- **The query** (`merge_query`): per pull request its number, state, draft state, title and labels, GitHub's merge
  state, its head, its base branch and the base GitHub records on it, the tip of its base branch, the parents of its
  test merge commit and the count of its changed files, plus `rateLimit`, as every query of the reader asks.
- **What the reader may weigh** (`answers`): only a node that is present, in form, of the asked number and named by no
  error of the answer. An error outside the asked nodes, or a repository GitHub did not answer, leaves every node of
  the batch out. A hold (the guard's `throttled`, GitHub's `rate_limited`, also a secondary limit) ends the pass as
  every read of the reader does, and the keys wait again with their reasons.
- **What may be written** (`usable`, decided under the row's lock in `agent_hub.pulls.store.write_merge_state`): only an
  answer for the open pull request's stored head commit and base branch, and for a listed base branch whose head the
  hub holds, for exactly that tip. GitHub's `MERGEABLE` counts only when its test merge commit has exactly the head and
  the tip of the base branch of the same answer as its two parents (ADR-1417 addendum); otherwise the full read
  decides. `UNKNOWN` is written as not answered yet, as the full read writes it, and the reader reads the key again
  after `reader.MERGEABLE_DELAYS`. The draft state, title and labels of the answer must equal the stored ones
  (`same_facts`), and an answer from which the stored row would derive `merge_ready` is never written
  (`store.write_merge_state`): the CI and the reviews that readiness rests on are read only by the full read.

Every key whose answer was not written - left out, not usable, or a batch that failed - stays in the pass's keys and is
read in full by the same pass, exactly as without the switch. Nothing here is a new queue, table or comparison.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from agent_hub.pulls.github_app import GraphQLAnswer
from agent_hub.pulls.graphql import (
    MAX_TITLE_CHARS,
    NUMBER_MAX,
    AnswerInvalid,
    _bool,
    _count,
    _cut,
    _get,
    _id,
    _list,
    _name,
    _sha,
    _text,
)
from agent_hub.pulls.queue import Item, Key

PULLS_MAX = 100
"""The pull requests of one repository one query asks at most."""
MERGE_ONLY = frozenset({"base_moved", "mergeable"})
"""The reasons of a key that ask for nothing but GitHub's merge state (`agent_hub.pulls.queue.REASONS`)."""
STATES = frozenset({"MERGEABLE", "CONFLICTING", "UNKNOWN"})
"""GitHub's answers whether a pull request can be merged (`MergeableState`)."""
_FRAGMENT = """
fragment Merge on PullRequest {
  number state isDraft title mergeable headRefOid baseRefName baseRefOid changedFiles
  labels(first: 100) { nodes { name } }
  baseRef { target { oid } }
  potentialMergeCommit { parents(first: 3) { nodes { oid } } }
}"""


@dataclass(frozen=True)
class Answer:
    """One pull request of a `merge_query` answer, with the fields `store.write_merge_state` reads like a `Pull`'s."""

    number: int
    state: str
    """`open` for an open pull request, else GitHub's state in lower case."""
    mergeable: str
    head_sha: str
    base: str
    base_sha: str
    """The base commit GitHub records on the pull request (`baseRefOid`), which the reader keeps with its answer."""
    base_tip: str | None
    """The tip of the base branch (`baseRef.target.oid`); None when GitHub no longer has the branch."""
    merge_parents: tuple[str, ...] | None
    """The parents of the test merge commit; None without one."""
    changed_files: int | None
    draft: bool
    title: str
    """Cut as the full read cuts it (`graphql.parse_pull`)."""
    labels: tuple[str, ...]
    """The first 100, each cut as the full read cuts it (`graphql.parse_pull`)."""


def merge_only(item: Item) -> bool:
    """Whether a key of the queue asks for nothing but GitHub's merge state of one pull request (`MERGE_ONLY`)."""
    return item.key.kind == "pull" and bool(item.reasons) and item.reasons <= MERGE_ONLY


def batches(
    items: Iterable[Item], awaited: frozenset[Key] = frozenset(), size: int = PULLS_MAX
) -> list[tuple[UUID, list[int]]]:
    """The numbers of the keys `merge_only` takes, by repository in the order of `items`, at most `size` per batch;
    a key of `awaited` (a reconciliation waits for its full read, `reader.Reconciling`) is never taken."""
    grouped: dict[UUID, list[int]] = {}
    for item in items:
        if merge_only(item) and item.key not in awaited:
            grouped.setdefault(item.key.repo_id, []).append(item.key.number)
    return [
        (repo_id, numbers[start : start + size])
        for repo_id, numbers in grouped.items()
        for start in range(0, len(numbers), size)
    ]


def merge_query(count: int) -> str:
    """The query of `count` pull requests of one repository (variables `owner`, `name`, `n0` to `n<count-1>`)."""
    if not 0 < count <= PULLS_MAX:
        raise ValueError(f"a query asks 1 to {PULLS_MAX} pull requests")
    names = "".join(f", $n{index}: Int!" for index in range(count))
    asked = "".join(f"\n    p{index}: pullRequest(number: $n{index}) {{ ...Merge }}" for index in range(count))
    return (
        f"query Merges($owner: String!, $name: String!{names}) {{\n  rateLimit {{ remaining resetAt }}\n"
        f"  repository(owner: $owner, name: $name) {{{asked}\n  }}\n}}{_FRAGMENT}"
    )


def merge_variables(owner: str, name: str, numbers: Sequence[int]) -> dict[str, Any]:
    """The variables of `merge_query(len(numbers))`."""
    return {"owner": owner, "name": name, **{f"n{index}": number for index, number in enumerate(numbers)}}


def parse_answer(node: Any) -> Answer:
    """One `...Merge` node; `AnswerInvalid` when a field is missing or out of form."""
    mergeable = _text(node, "mergeable")
    if mergeable not in STATES:
        raise AnswerInvalid("mergeable")
    state = _text(node, "state")
    base_ref = _get(node, "baseRef")
    merge = _get(node, "potentialMergeCommit")
    parents = None if merge is None else tuple(_sha(item, "oid") for item in _list(merge, "parents", "nodes"))
    labels = tuple(_cut(_text(label, "name"), 255) for label in _list(node, "labels", "nodes"))
    return Answer(
        number=_id(node, "number", top=NUMBER_MAX),
        state="open" if state == "OPEN" else state.lower(),
        mergeable=mergeable,
        head_sha=_sha(node, "headRefOid"),
        base=_name(node, "baseRefName"),
        base_sha=_sha(node, "baseRefOid"),
        base_tip=None if base_ref is None else _sha(base_ref, "target", "oid"),
        merge_parents=parents,
        changed_files=_count(node, "changedFiles"),
        draft=_bool(node, "isDraft"),
        title=_text(node, "title")[:MAX_TITLE_CHARS],
        labels=labels,
    )


def answers(answer: GraphQLAnswer, numbers: Sequence[int]) -> dict[int, Answer]:
    """The answers of a `merge_query` of `numbers` the reader may weigh, by number (module docstring): a node that is
    missing, null, out of form, of another number or named by an error of the answer is left out; an error outside
    the asked nodes, or a repository GitHub did not answer, leaves every one out."""
    aliases = {f"p{index}": number for index, number in enumerate(numbers)}
    failed: set[str] = set()
    for issue in answer.issues:
        step = issue.path[1] if issue.path[:1] == ("repository",) and len(issue.path) > 1 else None
        if not isinstance(step, str) or step not in aliases:
            return {}
        failed.add(step)
    repository = answer.data.get("repository")
    if not isinstance(repository, dict):
        return {}
    found: dict[int, Answer] = {}
    for alias, number in aliases.items():
        node = repository.get(alias)
        if alias in failed or node is None:
            continue
        try:
            parsed = parse_answer(node)
        except AnswerInvalid:
            continue
        if parsed.number == number:
            found[number] = parsed
    return found


def parents_match(answer: Answer) -> bool:
    """The ADR-1417 rule: the test merge commit has exactly the head and the tip of the base branch of the same answer
    as its two parents."""
    if answer.base_tip is None or answer.merge_parents is None:
        return False
    return sorted(answer.merge_parents) == sorted((answer.head_sha, answer.base_tip))


def usable(answer: Answer, head_sha: str, base: str, tip: str | None) -> bool:
    """Whether the answer may be written for an open pull request whose stored head is `head_sha` into the branch
    `base`, whose listed branch's stored head is `tip` (None: the branch is not listed or its head is not held); False
    when only a full read may decide (module docstring), also for a `MERGEABLE` of another pair (`parents_match`)."""
    if answer.state != "open" or answer.head_sha != head_sha or answer.base != base or answer.base_tip is None:
        return False
    if tip is not None and answer.base_tip != tip:
        return False
    return answer.mergeable != "MERGEABLE" or parents_match(answer)


def same_facts(answer: Answer, stored: Mapping[str, Any]) -> bool:
    """Whether the answer names the draft state, title and labels of the stored row (`store.write_merge_state`): the
    class and readiness derived with the merge state rest on them, so any difference leaves the key to the full
    read."""
    labels = tuple(stored["labels"] or ())
    return answer.draft == stored["draft"] and answer.title == stored["title"] and answer.labels == labels
