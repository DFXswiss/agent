"""What the hub computes at write time for a core pull request (ADR-1137 sections 4 and 5). Pure functions, no database.

**The CI rollup** (`rollup`): over the check runs and commit statuses of one head (`hub.core_check` of kinds
`check_run` and `status`; a check suite is kept but is no check of its own, as GitHub's `statusCheckRollup` counts
only runs and statuses). A row's result is its conclusion, `pending` while it has none:

- `failure`: at least one result of `FAILURE` (`failure`, `timed_out`, `cancelled`, `action_required`,
  `startup_failure`, and a commit status `error`);
- else `pending`: at least one result that is neither a failure nor in `SUCCESS` (no conclusion yet, `stale`);
- else `success`: every result in `SUCCESS` (`success`, `neutral`, `skipped`);
- `none` without any row.

The counts (`ci_counts`) are the rows per result, for example `{"success": 4, "pending": 1}`.

Only the newest run of a name counts (`counted_results`): a check run whose name a run with a higher GitHub ID (a
re-run) also carries, in the same workflow or where either row's workflow is unknown (`''`, a run the webhook hand-off
stored), is left out. Runs of one name in two named workflows both count, and so does a run whose App contradicts itself
(`apart`) beside every other of its name. A commit status is one row per context.
The hub's own `HUB_STATUSES` are no checks of the head and never count (`counts_as_check`). Neither does a check run of
the App that only shows something (`agent_hub.dfx_app.display`, ADR-3794), which is no row of `hub.core_check` at all:
a head with nothing else has the CI `none` and is not `merge_ready`. Nor does the status of a heavy check an earlier CI
controller left on the head (`agent_hub.pulls.leftovers`, ADR-4552). GitHub counts them, so the reconciliation compares
GitHub's state with the stored one and these entries together (`with_own`).

**The derived fields** (`derive`), in the order of ADR-1035 section 6 as ADR-1137 section 5 amends it:

- `release`: the head branch is `develop` or `staging`;
- `counted`: no release pull request, and its base is the repository's counting base (`develop` where the repository
  lists it, else its default branch);
- `merge_ready`: open, no draft, `mergeable` `clean` and current, CI `success`, and the reviews of every merge
  (`reviewed`): a Review 1 and a Review 2 that name the current head without defects, for every author - the
  one-review waiver of `one_review_authors` lets no pull request merge (ADR-1153), so it makes none ready to merge;
- the class: the first of `release`, `superseded` (a label or the title contains "supersed", any case), `draft`,
  `conflict` (`mergeable` `conflict`), `red` (CI `failure`), `merge_ready` and `waiting`.

`on_head` of a review is true exactly when the head it names is the current head.

**A release pull request of the flow** (`flow_release`) takes one flow branch into a later one: `develop` into
`staging`, `main` or `master`, and `staging` into `main` or `master` (`RELEASE_FLOW`). The two branches alone decide:
no stored fact says of every repository whether it has `staging`, so the rule does not ask, and `develop` straight into
`main` is a release beside a `staging` as well. None counts as an open pull request (ADR-1516 section 18), and every
count of them asks this one rule, in Python or in SQL (`flow_release_sql`), in core and covered repositories alike. The
stored `release` above is a wider fact the rules of reviews and merges read: it says nothing of the base, so a merge
back from `staging` into `develop` has it as well.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import LiteralString, NamedTuple, TypeGuard

FAILURE = frozenset({"failure", "timed_out", "cancelled", "action_required", "startup_failure", "error"})
SUCCESS = frozenset({"success", "neutral", "skipped"})
RELEASE_HEADS = frozenset({"develop", "staging"})
RELEASE_FLOW: tuple[tuple[LiteralString, tuple[LiteralString, ...]], ...] = (
    ("develop", ("staging", "main", "master")),
    ("staging", ("main", "master")),
)
"""The head of a release pull request of the flow and the bases it is released into (`flow_release`), in every
repository, whether it has `staging` or not."""
ROLLUP_KINDS = ("check_run", "status")
PENDING = "pending"
HUB_STATUS = "agent/hub"
"""The commit status in which the hub's pull request orchestration explains a head (`agent_hub.prflow.live`, ADR-1661
step 5), always `success` whatever it says."""
LIGHT_STATUS = "agent/light-checks"
"""The name of the check run - on a head from before ADR-3794 of the commit status - in which the hub shows the state
of the light checks on the page of the pull request (`agent_hub.prflow.cistatus`, PR-2915)."""
HUB_STATUSES = frozenset({HUB_STATUS, LIGHT_STATUS})
"""The hub's own statuses: no checks of the head but what the hub says about it, so the stored CI (`hub.core_pull.ci`)
leaves them out and every decision on it stays what it was (`counts_as_check`)."""


APART = "app contradicts itself: "
"""How the `workflow` of a check run begins whose App contradicts itself (`apart`)."""


def apart(github_id: int) -> str:
    """The `workflow` under which the hub keeps and counts a check run that does not prove who posted it
    (`agent_hub.dfx_app.display.unproven`): one of its own, so the run takes no other run's row and `counted_results`
    lets it neither replace another run nor be replaced."""
    return f"{APART}{github_id}"


class CheckRow(NamedTuple):
    """The fields of a row of `hub.core_check` the rollup reads, and when the check ended where a caller compares two
    results of one run (`reader._ended_last`); None everywhere else."""

    kind: str
    workflow: str
    name: str
    github_id: int
    conclusion: str | None
    completed_at: datetime | None = None


CheckState = tuple[str, int, str | None]
"""The kind, GitHub ID and conclusion of a check: what a read of it says, whatever row holds it."""


def superseded_by(row: CheckRow, other: CheckRow) -> bool:
    """Whether `other` is a newer run of the check `row`, which then counts no more (module docstring)."""
    return (
        row.kind == other.kind == "check_run"
        and row.name == other.name
        and other.github_id > row.github_id
        and (row.workflow == other.workflow or "" in (row.workflow, other.workflow))
        and not (row.workflow.startswith(APART) or other.workflow.startswith(APART))
    )


def newest(rows: Iterable[CheckRow]) -> list[CheckRow]:
    """Every one of the `rows` but a run a newer run of its name among them supersedes."""
    found = list(rows)
    return [row for row in found if not any(superseded_by(row, other) for other in found)]


def counted_results(rows: Iterable[CheckRow], answer: Iterable[CheckRow] = ()) -> list[str | None]:
    """The results of the rows of one head that count in the rollup: every row but a run a newer run of its name
    supersedes (module docstring). The checks of GitHub's `answer` count beside the rows: GitHub has left out itself
    what a newer run of the list replaced, so only a run of the `rows` supersedes one of them."""
    found, named = list(rows), list(answer)
    both = [*named, *found]
    return [
        *(row.conclusion for row in named if not any(superseded_by(row, other) for other in found)),
        *(row.conclusion for row in found if not any(superseded_by(row, other) for other in both)),
    ]


def superseding(ci: str, rows: Iterable[CheckRow]) -> frozenset[int]:
    """The GitHub IDs of all runs that supersede the counted `rows` of a head behind its stored CI `ci`, `failure` or
    `pending`: the rows that give this state themselves. Empty when no row gives it, or when one of them is superseded
    by none, so the state is justified. It says that the state may be out of date, not that it is: GitHub lists two runs
    of one name beside each other as well, of two Apps for example, and then both count."""
    by_name: dict[str, list[CheckRow]] = {}
    for row in rows:
        by_name.setdefault(row.name, []).append(row)
    found: set[int] = set()
    for same in by_name.values():
        for row in same:
            gives = row.conclusion in FAILURE if ci == "failure" else row.conclusion not in SUCCESS
            if not gives:
                continue
            newer = [other.github_id for other in same if superseded_by(row, other)]
            if not newer:
                return frozenset()
            found.update(newer)
    return frozenset(found)


def rollup(results: Iterable[str | None]) -> tuple[str, dict[str, int]]:
    """The CI state and the counts per result of the checks of one head (module docstring); `results` holds the
    conclusion of each check run and commit status, None while it has none."""
    counts: dict[str, int] = {}
    for result in results:
        key = result or PENDING
        counts[key] = counts.get(key, 0) + 1
    if not counts:
        return "none", counts
    if any(key in FAILURE for key in counts):
        return "failure", counts
    if all(key in SUCCESS for key in counts):
        return "success", counts
    return PENDING, counts


def counts_as_check(kind: str, name: str, heavy: frozenset[str] = frozenset()) -> bool:
    """Whether a check of a head counts in its stored CI: every check run and commit status but the hub's own
    `HUB_STATUSES` and the statuses of the contexts `heavy`, the heavy checks of the base's definition
    (`agent_hub.pulls.leftovers`; none where it is not known, so all count)."""
    return kind in ROLLUP_KINDS and not (kind == "status" and (name in HUB_STATUSES or name in heavy))


def with_own(ci: str, own: Iterable[str]) -> str:
    """The CI state GitHub's `statusCheckRollup` gives for a head whose stored CI is `ci` and on which the entries the
    stored CI leaves out - the hub's own `HUB_STATUSES`, the check runs that only show something (ADR-3794) and the
    statuses a heavy check left (`agent_hub.pulls.leftovers`) - have the results `own`: GitHub counts them, the stored
    CI does not, and the reconciliation compares the two (`agent_hub.pulls.reader`)."""
    states = {ci, *("failure" if one in FAILURE else "success" if one in SUCCESS else PENDING for one in own)}
    return next((state for state in ("failure", PENDING, "success") if state in states), ci)


@dataclass(frozen=True)
class Facts:
    """The fields of a core pull request the derived fields depend on."""

    state: str
    draft: bool
    title: str
    labels: Sequence[str]
    base: str
    head: str
    head_sha: str
    mergeable: str | None = None
    mergeable_current: bool = False
    ci: str = "none"
    review1_result: str | None = None
    review1_head_sha: str | None = None
    review2_result: str | None = None
    review2_head_sha: str | None = None


@dataclass(frozen=True)
class Derived:
    """The fields the hub writes from `Facts` (module docstring)."""

    pull_class: str
    counted: bool
    merge_ready: bool
    release: bool
    review1_on_head: bool
    review2_on_head: bool

    def columns(self) -> Mapping[str, object]:
        """The columns of `hub.core_pull` these values are written to."""
        return {
            "class": self.pull_class,
            "counted": self.counted,
            "merge_ready": self.merge_ready,
            "release": self.release,
            "review1_on_head": self.review1_on_head,
            "review2_on_head": self.review2_on_head,
        }


def superseded(title: str, labels: Iterable[str]) -> bool:
    return any("supersed" in text.lower() for text in (title, *labels))


def reviewed(facts: Facts) -> bool:
    """The reviews of every merge (ADR-1153, `agent_hub.automerge.rules.review`): a Review 1 and a Review 2 that name
    exactly the current head and report no defect, whoever opened the pull request (`one_review_authors` waives
    nothing). `merge_ready` reads them so; the A38 guard's waiver stays the Ready rule's alone."""
    return all(
        result == "no_defect" and head == facts.head_sha
        for result, head in (
            (facts.review1_result, facts.review1_head_sha),
            (facts.review2_result, facts.review2_head_sha),
        )
    )


def derive(facts: Facts, counting_base: str | None) -> Derived:
    """The derived fields of `facts` (module docstring); `counting_base` is the repository's counting base (None while
    the hub knows none: nothing is counted)."""
    release = facts.head in RELEASE_HEADS
    on1 = facts.review1_head_sha == facts.head_sha
    on2 = facts.review2_head_sha == facts.head_sha
    merge_ready = (
        facts.state == "open"
        and not facts.draft
        and facts.mergeable == "clean"
        and facts.mergeable_current
        and facts.ci == "success"
        and reviewed(facts)
    )
    if release:
        pull_class = "release"
    elif superseded(facts.title, facts.labels):
        pull_class = "superseded"
    elif facts.draft:
        pull_class = "draft"
    elif facts.mergeable == "conflict":
        pull_class = "conflict"
    elif facts.ci == "failure":
        pull_class = "red"
    elif merge_ready:
        pull_class = "merge_ready"
    else:
        pull_class = "waiting"
    return Derived(pull_class, counts(facts.base, facts.head, counting_base), merge_ready, release, on1, on2)


def counts(base: str, head: str, counting_base: str | None) -> bool:
    """`counted` of a pull request into `base` from `head`: no release pull request, and into the repository's
    counting base (None while the hub knows none: nothing is counted)."""
    return head not in RELEASE_HEADS and counting_base is not None and base == counting_base


def flow_release(base: str, head: str) -> bool:
    """Whether the pull request into `base` from `head` is a release pull request of the flow (module docstring)."""
    return any(head == source and base in bases for source, bases in RELEASE_FLOW)


def flow_release_sql(alias: LiteralString) -> LiteralString:
    """`flow_release` as a condition on the columns `base` and `head` of `alias`."""
    parts: list[LiteralString] = [
        "(" + alias + ".head = '" + source + "' AND " + alias + ".base IN ('" + "', '".join(bases) + "'))"
        for source, bases in RELEASE_FLOW
    ]
    return "(" + " OR ".join(parts) + ")"


def counting_base(branches: Iterable[str], default_branch: str | None) -> str | None:
    """`develop` where the repository lists it, else its default branch (ADR-1035 section 6, the counting rule)."""
    return "develop" if "develop" in set(branches) else default_branch


def storable(value: object) -> TypeGuard[str]:
    """A text PostgreSQL stores: valid UTF-8 (no lone surrogate, which JSON allows) and no NUL character - the same
    rule for every writer of GitHub's text (webhook hand-off and reader)."""
    if not isinstance(value, str) or "\x00" in value:
        return False
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def change_value(value: object) -> str | None:
    """The text of an old or new value of a `hub.core_pull_change` row, the same for every writer (webhook hand-off
    and reader): None stays None, a boolean is `true` or `false`, anything else its `str`."""
    if value is None:
        return None
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)
