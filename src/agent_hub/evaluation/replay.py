"""What the hub would have merged by itself, read from the decisions it stored (`agent-hub evaluation self-merge`).

The job `evaluation.decide` keeps one decision per open pull request (`hub.core_pull_decision`), and every version it
replaced stays in `hub.row_history` (E-66). This module puts the versions of the last days together again and asks of
each one whether the hub merging every finished pull request into the default branch by itself would have merged that
head: the decision is of exactly the pull request's head, and no rule fails but the ones that rule lifts (`LIFTED`: a
finished draft leaves draft by itself; where Review 2 follows the merge by the setting as it is now,
`agent_hub.automerge.mergerules`, a missing Review 2 holds nothing, whatever the switch says, while a recorded merge
blocker holds as everywhere). A head whose decision only waited for a person's order (`person`) has no failing rule, so
its class of ADR-1276 holds nothing back here.

It compares each such head with what happened and with the review records of that head:

- `merged_same_head`: the pull request was merged at that head;
- `replaced`: a newer head replaced it before a merge, so the hub would have merged a head its author still changed;
- `not_merged`: the pull request was closed, or is still open, at that head;
- `merged_unfinished`: it was merged at a head the stored decisions never saw finished, with the rules that failed last;
- `open_blockers`: a review record of a finished head names a merge blocker. This must never happen: the command then
  exits with 1;
- `review2_blockers`: the Review 2 of a finished head names a merge blocker where Review 2 follows the merge, and the
  head was not merged after it was recorded. The hub merges before such a Review 2: its finding goes to a follow-up, so
  it is counted and is no failure. One recorded before the merge of that head is an `open_blockers` like any other: a
  merge blocker any review recorded holds the merge (owner decision of 2026-12-27, ADR-1153).

What the stored decisions do not say, and the report therefore names per head instead of judging it: whether the pull
request was a draft then (`draft`, on which a session may still have worked) and the freeze and the settings of a link,
which belong to one merge request (ADR-1869 section 3).

Everything is read in one snapshot (REPEATABLE READ, read only), in pages by a key; nothing is written and nothing is
read at GitHub. Codes, numbers and SHAs only, no title and no name of a person (E-67).
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any
from uuid import UUID

from agent_hub.automerge import mergerules
from agent_hub.crypto.encoding import format_time

LIFTED = frozenset({"draft"})
"""The failing rules a finished pull request may still have: the hub marks it ready itself."""
UNDECIDED = frozenset({"unknown", "ended"})
"""The verdicts that say nothing about the head's conditions."""
PAGE = 1_000
"""Rows one statement reads."""
SNAPSHOT = "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"
HISTORY = (
    "SELECT id, changed_at, (row_key ->> 'repo_id')::uuid, (row_key ->> 'number')::integer, old_values"
    " FROM hub.row_history WHERE table_name = 'core_pull_decision' AND changed_at >= %(at)s"
    " AND (changed_at, id) > (%(at)s, %(id)s) ORDER BY changed_at, id LIMIT %(limit)s"
)
"""The replaced versions after a position, the oldest first (`row_history_table`)."""
DECISIONS = (
    "SELECT d.repo_id, d.number, r.full_name, d.head_sha, d.assessed_sha, d.verdict, d.blockers,"
    " p.state, p.head_sha, p.merged_at, " + mergerules.FACT + " IS NOT NULL"
    " FROM hub.core_pull_decision d JOIN hub.core_repo r ON r.id = d.repo_id"
    " JOIN hub.core_pull p ON p.repo_id = d.repo_id AND p.number = d.number"
    " WHERE (d.repo_id, d.number) > (%(repo)s, %(number)s) AND p.base = r.default_branch"
    " AND r.unlisted_at IS NULL AND r.coordinated"
    " AND (p.state = 'open' OR COALESCE(p.merged_at, p.closed_at) >= %(since)s)"
    " ORDER BY d.repo_id, d.number LIMIT %(limit)s"
)
"""The newest decision, the state and whether Review 2 follows the merge (`mergerules.FACT`) of the pull requests into
the default branch that are open or ended in the period, after a key (the primary key of `hub.core_pull_decision`)."""
RECORDS = (
    "SELECT repo_id, number, head_sha, run, blockers, at FROM hub.pull_record"
    " WHERE kind IN ('review', 'carried_review')"
    " AND (repo_id, number, head_sha) IN"
    " (SELECT * FROM unnest(%(repos)s::uuid[], %(numbers)s::integer[], %(heads)s::text[]) u(repo, number, head))"
    " ORDER BY kind = 'review'"
)
"""The review records of the finished heads, those carried over to one first, so a review of the head itself replaces it
in the map the caller builds (`pull_record_head`)."""

Key = tuple[UUID, int]
Record = tuple[int, datetime]
"""The merge blockers a review record names and when it was recorded."""


@dataclass(frozen=True)
class Version:
    """One stored decision and since when it was the newest one."""

    since: datetime
    head: str
    assessed: str | None
    verdict: str
    blockers: tuple[str, ...]

    def finished(self, lifted: frozenset[str]) -> bool:
        """The hub would merge this head by itself (module docstring); `lifted` are the pull request's `Pull.lifted`."""
        decided = self.assessed == self.head and self.verdict not in UNDECIDED
        return decided and set(self.blockers) <= lifted


@dataclass(frozen=True)
class Pull:
    """A pull request into the default branch and its newest decision."""

    key: Key
    repo: str
    newest: Mapping[str, Any]
    state: str
    head: str
    merged_at: datetime | None
    review2_after: bool
    """Review 2 follows the merge of this pull request by the setting once the switch is on."""

    @property
    def lifted(self) -> frozenset[str]:
        """The failing rules that hold nothing back here (module docstring). `merge_blockers` is never one of them: it
        fails for a recorded blocker of either review, so a Review 2 with one finishes no head."""
        return LIFTED | {"review2"} if self.review2_after else LIFTED

    def followed(self, head: str, recorded: datetime) -> bool:
        """A Review 2 of `head` recorded then held no merge: it follows the merge, and that head was not merged after
        it."""
        merged_after = head == self.head and self.merged_at is not None and self.merged_at > recorded
        return self.review2_after and not merged_after


@dataclass
class Report:
    """The lines of the pull requests, one each, and their counts."""

    pulls: list[dict[str, Any]] = field(default_factory=list)
    counts: dict[str, int] = field(default_factory=dict)

    def count(self, name: str) -> None:
        self.counts[name] = self.counts.get(name, 0) + 1


def versions(
    newest: Mapping[str, Any], replaced: Iterable[tuple[datetime, Mapping[str, Any]]], since: datetime
) -> list[Version]:
    """The decisions of one pull request in the period, the oldest first: `newest` is the row as it is now, `replaced`
    its history, the oldest first, each with the time it was replaced and the values that changed then. A version holds
    the values of the one after it but for those."""
    found: list[Version] = []
    state = dict(newest)
    kept = list(replaced)
    for position in range(len(kept), -1, -1):
        if position < len(kept):
            state = {**state, **{name: value for name, value in kept[position][1].items() if name in state}}
        found.append(
            Version(
                since=kept[position - 1][0] if position else since,
                head=str(state["head_sha"]),
                assessed=None if state["assessed_sha"] is None else str(state["assessed_sha"]),
                verdict=str(state["verdict"]),
                blockers=tuple(str(code) for code in state["blockers"]),
            )
        )
    return found[::-1]


def line_of(
    pull: Pull, decided: list[Version], records: Mapping[tuple[UUID, int, str], Mapping[int, Record]]
) -> dict[str, Any]:
    """The report's line of one pull request (module docstring)."""
    first: dict[str, Version] = {}
    for version in decided:
        if version.finished(pull.lifted):
            first.setdefault(version.head, version)
    heads = []
    for head, version in first.items():
        reviews = records.get((*pull.key, head), {})
        second = reviews.get(2)
        later = second[0] if second is not None and pull.followed(head, second[1]) else 0
        if head != pull.head:
            outcome = "replaced"
        elif pull.state == "merged":
            outcome = "merged_same_head"
        else:
            outcome = "not_merged"
        heads.append(
            {
                "head_sha": head,
                "finished_at": format_time(version.since),
                "draft": "draft" in version.blockers,
                "outcome": outcome,
                "review_records": len(reviews),
                "open_blockers": sum(blockers for blockers, _at in reviews.values()) - later,
                "review2_blockers": later,
            }
        )
    line: dict[str, Any] = {
        "repo": pull.repo,
        "number": pull.key[1],
        "state": pull.state,
        "merged_at": None if pull.merged_at is None else format_time(pull.merged_at),
        "heads": heads,
    }
    if pull.state == "merged" and pull.head not in first:
        last = next((v for v in reversed(decided) if v.head == pull.head and v.verdict != "ended"), None)
        line["merged_unfinished"] = None if last is None else {"verdict": last.verdict, "blockers": list(last.blockers)}
    return line


def _history(connection: Any, since: datetime, page: int) -> dict[Key, list[tuple[datetime, Mapping[str, Any]]]]:
    found: dict[Key, list[tuple[datetime, Mapping[str, Any]]]] = {}
    at, last = since, UUID(int=0)
    while True:
        rows = connection.execute(HISTORY, {"at": at, "id": last, "limit": page}).fetchall()
        for _id, changed_at, repo, number, old in rows:
            found.setdefault((repo, int(number)), []).append((changed_at, old))
        if len(rows) < page:
            return found
        last, at = rows[-1][0], rows[-1][1]


def _pulls(connection: Any, since: datetime, page: int) -> Iterator[Pull]:
    repo, number = UUID(int=0), 0
    while True:
        params = {"repo": repo, "number": number, "since": since, "limit": page}
        rows = connection.execute(DECISIONS, params).fetchall()
        for row in rows:
            newest = {"head_sha": row[3], "assessed_sha": row[4], "verdict": row[5], "blockers": row[6]}
            yield Pull((row[0], int(row[1])), str(row[2]), newest, str(row[7]), str(row[8]), row[9], bool(row[10]))
        if len(rows) < page:
            return
        repo, number = rows[-1][0], int(rows[-1][1])


def _records(
    connection: Any, heads: list[tuple[UUID, int, str]], page: int
) -> dict[tuple[UUID, int, str], dict[int, Record]]:
    """The merge blockers of each review record of `heads` and its time, by its run."""
    found: dict[tuple[UUID, int, str], dict[int, Record]] = {}
    for start in range(0, len(heads), page):
        part = heads[start : start + page]
        params = {
            "repos": [repo for repo, _number, _head in part],
            "numbers": [number for _repo, number, _head in part],
            "heads": [head for _repo, _number, head in part],
        }
        for repo, number, head, run, blockers, at in connection.execute(RECORDS, params).fetchall():
            found.setdefault((repo, int(number), str(head)), {})[int(run)] = (int(blockers), at)
    return found


def report(connection: Any, since: datetime, page: int = PAGE) -> Report:
    """The report of the pull requests decided since `since` (module docstring), in the caller's transaction, which this
    opens as REPEATABLE READ and read only."""
    connection.execute(SNAPSHOT)
    replaced = _history(connection, since, page)
    decided = [
        (pull, versions(pull.newest, replaced.get(pull.key, []), since)) for pull in _pulls(connection, since, page)
    ]
    finished = sorted(
        {(*pull.key, version.head) for pull, found in decided for version in found if version.finished(pull.lifted)},
        key=lambda head: (str(head[0]), head[1], head[2]),
    )
    records = _records(connection, finished, page)
    result = Report()
    for pull, found in decided:
        line = line_of(pull, found, records)
        result.count("pulls")
        for head in line["heads"]:
            result.count(str(head["outcome"]))
            for name in ("open_blockers", "review2_blockers"):
                if head[name]:
                    result.count(name)
        if "merged_unfinished" in line:
            result.count("merged_unfinished")
        if line["heads"] or "merged_unfinished" in line:
            result.pulls.append(line)
    return result
