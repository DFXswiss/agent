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
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import NamedTuple, TypeGuard

FAILURE = frozenset({"failure", "timed_out", "cancelled", "action_required", "startup_failure", "error"})
SUCCESS = frozenset({"success", "neutral", "skipped"})
RELEASE_HEADS = frozenset({"develop", "staging"})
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
    """The fields of a row of `hub.core_check` the rollup reads."""

    kind: str
    workflow: str
    name: str
    github_id: int
    conclusion: str | None


def _superseded(row: CheckRow, other: CheckRow) -> bool:
    return (
        row.kind == other.kind == "check_run"
        and row.name == other.name
        and other.github_id > row.github_id
        and (row.workflow == other.workflow or "" in (row.workflow, other.workflow))
        and not (row.workflow.startswith(APART) or other.workflow.startswith(APART))
    )


def counted_results(rows: Iterable[CheckRow]) -> list[str | None]:
    """The results of the rows of one head that count in the rollup: every row but a run a newer run of its name
    supersedes (module docstring)."""
    found = list(rows)
    return [row.conclusion for row in found if not any(_superseded(row, other) for other in found)]


def behind(ci: str, rows: Iterable[tuple[CheckRow, int]]) -> bool:
    """Whether one of the counted `rows` of a head, each with the moment of its last write (`read_at`), stands behind
    its stored CI `ci`: for `failure` and `pending` one that gives this state itself, for any other state any row. A run
    stands behind nothing once a newer run that supersedes it was written strictly later.

    So a read for this alone (`Stored.miscounted`) is not repeated without a later write: it writes the row of every run
    GitHub lists with the moment it began, and one of these rows gives the CI it writes (`graphql.one_per_row`). Every
    row it did not write is older, whatever its run, so it supersedes none of them; and of two runs it wrote GitHub
    lists both, as runs of two Apps or workflows, and both count.

    Two writes are later. A delivery handed over after the read began orders the next read, also one that came while
    GitHub answered, when it has a row of its own; in a row the read writes as well, the answer from before the delivery
    replaces it, and that run waits for the next delivery or read. And the read of a listed branch at the same head: of
    a head with more checks than it lists it writes the runs of a name all with one moment when one of them is new, else
    none (`store.news_of`), so it orders a read for a new run and not for the same runs again, and no run it lists
    supersedes another one it lists.

    One case repeats: a run it lists shares its row with a lower, worse one beyond the listing. The read stores the
    worse one and the listing the other, which it takes for new each time. Where no run it lists gives the stored state
    and each one beyond it that does is superseded so, every second reconciliation orders a read; the stored CI stays
    what GitHub's checks give."""
    by_name: dict[str, list[tuple[CheckRow, int]]] = {}
    for row, written in rows:
        by_name.setdefault(row.name, []).append((row, written))
    results = [
        row.conclusion or PENDING
        for same in by_name.values()
        for row, written in same
        if not any(moment > written and _superseded(row, other) for other, moment in same)
    ]
    if ci == "failure":
        return any(result in FAILURE for result in results)
    if ci == PENDING:
        return any(result not in SUCCESS for result in results)
    return bool(results)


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
