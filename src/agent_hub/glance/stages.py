"""Whether a merged change is contained in each later branch of its repository's release flow (TASK-GLANCE).

A stage is a branch of the flow of `src/agent_hub/pulls/core_repos.json` after the pull request's base (for example
`staging` and `main` after `develop`). The decision uses only GitHub's comparisons, which a `Source` answers: for a
branch `ref` and a commit `sha`, GitHub's `Ref.compare(headRef: sha)` names the commit `IDENTICAL` to the branch head,
`BEHIND` it (contained), `AHEAD` of it or `DIVERGED` from it, with `behindBy`, the number of commits of the branch head
the commit does not contain. Nothing is guessed: a question GitHub does not answer makes the stage `unknown`.

Per later branch `S`, with `P` the branch before it and `C` the carrier (the commit that carries the change on `P`;
on the base it is the pull request's merge commit `M`):

1. **Contained** (`via: ancestor`): `C` is `IDENTICAL` to or `BEHIND` the head of `S`. This holds for a release
   pull request merged with a merge commit and for any other way the commit reached `S`. The stored carrier of `S`
   is `C`; which commit the next stage goes on with is point 5.
2. **Carried by a squash- or rebase-merged release pull request** (`via: release_pull`): `C` is not contained, but a
   release pull request `R` from `P` into `S`, merged after the pull request, had a head that contained `C`, and the
   commit `R` was merged as (`R`'s merge commit `M_R`) is contained in `S`. Then the change's content is on `S` and
   `M_R` becomes the carrier of the next stage.
   GitHub compares only a branch with a commit, never two commits, so "the head of `R` contains `C`" is decided on
   `P`: `R`'s head was a head of `P` (the head branch of a release pull request is `P`), and `C` is a commit made on
   `P` (GitHub's merge commit of the pull request, or the merge commit of the previous release). Both lie on the line
   of heads `P` had over time, and of two commits on that line one contains the other. While both are still contained
   in `P`'s head, the one that contains the other is the one fewer commits behind it: `R`'s head contains `C` exactly
   when `behindBy(R.head) <= behindBy(C)`. A release pull request merged before the pull request cannot contain it and
   is never asked. The first such `R` (by its merge time) also gives the time a stage was reached, for both ways.
3. **Outstanding**: neither holds, and both were asked. Every later stage is then asked only whether `C` is contained
   (point 1), since no release pull request from a branch without the change can carry it; where it is not, that stage
   is outstanding as well.
4. **Unknown** with its reason: GitHub answers no comparison (`compare_failed`), names no merge commit of the pull
   request or of the carrying release pull request (`merge_commit_unknown`), or the carrier is no longer contained in
   the branch it was on, or a merged release pull request's commit is not contained in its base
   (`history_rewritten`, a force push). Later stages are then asked only whether `C` is contained (point 6).
5. **The carrier of the next stage** must be a commit on the line of heads of `S`, or the rule of point 2 does not
   hold there: `C` is on the line of `P`, and on `S` its `behindBy` counts commits of `S` alone (earlier release
   merges), so an older release from `S` merged before the change reached `S` could pass as carrying it. After point
   2 the next carrier is `M_R`. After point 1 it is the merge commit of the carrying release pull request found on
   `S` (valid there, because `C` was on the line of `P`): GitHub's merge commit of a release merged with a merge
   commit is a head of `S`. When no carrying release was found, or GitHub names no merge commit of it, the later
   stages are asked only whether `C` is contained (point 6).
6. **The carrier is unknown** (`carrier_unknown`): after a stage reached without a carrier on its line of heads (point
   5) or after an unknown stage (point 4), a later stage that does not contain `C` is `unknown`, never `outstanding`:
   a squash- or rebase-merged release pull request from the stage before could have carried the change without `C`,
   and the commit to ask for is not known. Every stage after that one is `carrier_unknown` too, unless it contains `C`.

`decide` asks the `Source` once per stage and once more for the commit of a carrying release pull request; the
caller (`agent_hub.glance.check`) stores the outcomes. The tests feed it the answers of real git repositories.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Protocol

CONTAINED = frozenset({"IDENTICAL", "BEHIND"})
"""GitHub's comparison statuses that name the commit contained in the branch head."""
MAX_RELEASES = 10
"""At most this many merged release pull requests are asked per stage (the oldest after the pull request first)."""


@dataclass(frozen=True)
class Compared:
    """GitHub's answer to `ref.compare(headRef: sha)`: its status and `behindBy`."""

    status: str
    behind_by: int


@dataclass(frozen=True)
class Answer:
    """The answers of one question to the `Source`: per (branch, commit) the comparison (None: GitHub answered none),
    per pull request number its merge commit (None: none), per branch its head (None: no such branch)."""

    compares: Mapping[tuple[str, str], Compared | None]
    merges: Mapping[int, str | None]
    heads: Mapping[str, str | None]


class Source(Protocol):
    """What GitHub answers about one repository (the hub's App: `agent_hub.glance.github.AppSource`)."""

    async def ask(self, compares: Sequence[tuple[str, str]], pulls: Sequence[int]) -> Answer: ...


@dataclass(frozen=True)
class Release:
    """A merged release pull request from `head` into `base` as the hub stores it (`hub.core_pull`)."""

    number: int
    base: str
    head: str
    head_sha: str
    merged_at: datetime


@dataclass(frozen=True)
class Outcome:
    """The decision for one later branch (the columns of `hub.core_pull_stage`)."""

    branch: str
    state: str
    via: str | None = None
    reached_at: datetime | None = None
    reason: str | None = None
    release_number: int | None = None
    carrier_sha: str | None = None
    branch_sha: str | None = None


def later_branches(flow: Sequence[str], base: str) -> tuple[str, ...]:
    """The branches of the flow after `base`; none when `base` is not in the flow."""
    return tuple(flow[flow.index(base) + 1 :]) if base in flow else ()


def _carrying(
    releases: Sequence[Release], own: Compared, compares: Mapping[tuple[str, str], Compared | None], prev: str
) -> Release | None:
    """The first release pull request whose head contains the carrier (module docstring, point 2)."""
    for release in releases:
        found = compares.get((prev, release.head_sha))
        if found is not None and found.status in CONTAINED and found.behind_by <= own.behind_by:
            return release
    return None


@dataclass
class _Walk:
    """The state of the walk along the flow: the branch before, the carrier, whether the carrier is on it, and whether
    the commit that carries the change on the branch before is unknown (module docstring, point 6)."""

    prev: str
    carrier: str
    chain: bool = True
    lost: bool = False


async def decide(
    source: Source,
    *,
    flow: Sequence[str],
    base: str,
    merge_sha: str | None,
    merged_at: datetime,
    releases: Sequence[Release],
    previous: Mapping[str, datetime],
    now: datetime,
) -> list[Outcome]:
    """The outcome of every later branch of `flow` after `base` (module docstring). `releases`: the merged release pull
    requests of the repository; `previous`: the time a stage was first found reached, kept for a stage reached again
    without a release pull request that names its time."""
    later = later_branches(flow, base)
    if merge_sha is None:
        return [Outcome(branch, "unknown", reason="merge_commit_unknown") for branch in later]
    walk = _Walk(base, merge_sha)
    found: list[Outcome] = []
    for branch in later:
        outcome, follow = await _stage(
            source, walk, branch, merged_at=merged_at, releases=releases, previous=previous, now=now
        )
        found.append(outcome)
        # the next stage goes on only with a commit on this branch's line of heads (module docstring, point 5)
        if follow is None:
            walk.chain = False
            # only a stage known to lack the change keeps the later ones knowable (module docstring, point 6)
            walk.lost = walk.lost or outcome.state != "outstanding"
        else:
            walk.carrier = follow
        walk.prev = branch
    return found


def _candidates(releases: Sequence[Release], branch: str, prev: str, merged_at: datetime) -> list[Release]:
    wanted = [r for r in releases if r.base == branch and r.head == prev and r.merged_at >= merged_at]
    return sorted(wanted, key=lambda r: (r.merged_at, r.number))[:MAX_RELEASES]


async def _stage(
    source: Source,
    walk: _Walk,
    branch: str,
    *,
    merged_at: datetime,
    releases: Sequence[Release],
    previous: Mapping[str, datetime],
    now: datetime,
) -> tuple[Outcome, str | None]:
    """The outcome of `branch` and the commit the next stage goes on with (None: the next stage is asked only whether
    the carrier is contained, module docstring point 5)."""
    candidates = _candidates(releases, branch, walk.prev, merged_at) if walk.chain else []
    questions = [(branch, walk.carrier)]
    if walk.chain:
        questions += [(walk.prev, walk.carrier)] + [(walk.prev, r.head_sha) for r in candidates]
    answer = await source.ask(questions, [r.number for r in candidates])
    head, direct = answer.heads.get(branch), answer.compares.get((branch, walk.carrier))
    if head is None or direct is None:
        return Outcome(branch, "unknown", reason="compare_failed", branch_sha=head), None
    own = answer.compares.get((walk.prev, walk.carrier)) if walk.chain else None
    contained = own is not None and own.status in CONTAINED
    carried = _carrying(candidates, own, answer.compares, walk.prev) if own is not None and contained else None
    if direct.status in CONTAINED:
        at = carried.merged_at if carried is not None else previous.get(branch, now)
        number = None if carried is None else carried.number
        # the carrier is on the line of the branch before; on this branch the carrying release's merge commit is
        follow = None if carried is None else answer.merges.get(carried.number)
        return Outcome(branch, "reached", "ancestor", at, None, number, walk.carrier, head), follow
    if walk.chain and own is None:
        return Outcome(branch, "unknown", reason="compare_failed", branch_sha=head), None
    if walk.chain and own is not None and own.status not in CONTAINED:
        return Outcome(branch, "unknown", reason="history_rewritten", branch_sha=head), None
    if carried is None:
        # outstanding only where knowable: not after a stage without a known carrier (module docstring, point 6); as of
        # the releases the hub has stored, so the caller checks again when it stores a later one (`check.due`)
        missing = Outcome(branch, "unknown", reason="carrier_unknown") if walk.lost else Outcome(branch, "outstanding")
        return replace(missing, branch_sha=head), None
    outcome = await _squashed(source, branch, carried, answer.merges.get(carried.number), head)
    return outcome, outcome.carrier_sha if outcome.state == "reached" else None


async def _squashed(source: Source, branch: str, carried: Release, commit: str | None, head: str) -> Outcome:
    """Point 2 of the module docstring: the commit the carrying release pull request was merged as is on `branch`."""
    if commit is None:
        return Outcome(branch, "unknown", reason="merge_commit_unknown", release_number=carried.number, branch_sha=head)
    found = (await source.ask([(branch, commit)], [])).compares.get((branch, commit))
    if found is None:
        return Outcome(branch, "unknown", reason="compare_failed", release_number=carried.number, branch_sha=head)
    if found.status not in CONTAINED:
        return Outcome(branch, "unknown", reason="history_rewritten", release_number=carried.number, branch_sha=head)
    return Outcome(branch, "reached", "release_pull", carried.merged_at, None, carried.number, commit, head)
