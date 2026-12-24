"""The visual baseline carry of ADR-1525 by the hub's visual review records (docs/platform/pull-request-records.md,
the kind `visual_review`, switches `records_decide` and `pull_records_visual_review`).

While both switches are on (`on`), the visual review comment is no longer posted and the review columns take Review 1
and Review 2 only from review records (`agent_hub.automerge.review_columns`). The carry therefore reads the records:

- **Built** (`with_carry`): the facts build of a pull request whose current head has visual review records
  (`agent_hub.records.store.visual_of_heads`, read once per pass by `agent_hub.automerge.hubfacts.build_due`) adds the
  fact `visual_carried` (`KEY`, `entries`: each with the ID of its deciding record), the reviewed heads the carry
  keeps for the head (`rules.guard.carried`): the head a
  descendant of each, each a descendant of the pull request's base, only screenshot baselines changed, the newest
  record of the head and that reviewed head approved without defects for exactly those baselines, every baseline a
  regular file and a whole PNG at both ends. A build without records adds nothing.
- **Counted** (`review_columns`): a run counts for the head when the kept facts of exactly the head name a reviewed
  head whose review record of that run has a review row without defects, and the newest visual record of the head
  and that reviewed head is still approved - so a later rejection withdraws the carry at once, before the next build.

With either switch off the build reads no visual record and adds no fact, so the carry counts nothing; with
`records_decide` off the review columns are read by no statement at all. Both switches are turned on and off together in
the one activation (docs/platform/pull-request-records.md, "The one activation").
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import replace
from typing import TYPE_CHECKING, Any

from agent_hub.automerge import review_columns
from agent_hub.automerge.rules import visual_copy
from agent_hub.features import PULL_RECORDS_VISUAL_REVIEW

if TYPE_CHECKING:
    from agent_hub.automerge.hubfacts import Built
    from agent_hub.records.store import HeadVisual

KEY = "visual_carried"
"""The fact of the reviewed heads the carry keeps for the head (module docstring, "Built")."""


def on(switches: Any) -> bool:
    """Whether the facts build reads the visual records: `records_decide` of this process (`review_columns.records`)
    and `pull_records_visual_review` of `switches` (none, a test's: off); no statement."""
    return review_columns.records() and switches is not None and bool(switches.enabled(PULL_RECORDS_VISUAL_REVIEW))


def recorded(records: Sequence[HeadVisual], head: str) -> list[visual_copy.Recorded]:
    """The visual review records of `head` in the form of the carry (`visual_copy.Recorded`)."""
    return [
        visual_copy.Recorded(
            head=record.head,
            base=record.visual.base,
            result=record.visual.result,
            defects=record.visual.defects,
            files=record.visual.files,
            digest=record.visual.digest,
            at=record.at,
            ident=str(record.id),
        )
        for record in records
        if record.head == head
    ]


async def with_carry(read: Any, repo: str, number: int, built: Built, records: Sequence[HeadVisual]) -> Built:
    """The build with `KEY` when its head has visual review records (module docstring, "Built"); else unchanged. The
    pull request is the build's own read again (`AppRead` gives it from its memo); one out of the guard's form carries
    nothing (`rules.guard.snapshot_of`)."""
    from agent_hub.automerge.rules import guard  # noqa: PLC0415 - the rules are imported when a build runs

    found = recorded(records, built.head_sha)
    if not found:
        return built
    pull = await read.get(f"/repos/{repo}/pulls/{number}")
    carried = await guard.carried(read, repo, pull if isinstance(pull, dict) else {}, built.head_sha, found)
    return replace(built, facts={**built.facts, KEY: entries(records, built.head_sha, carried)})


def entries(records: Sequence[HeadVisual], head: str, carried: Sequence[str]) -> list[dict[str, str]]:
    """The fact `KEY`: each carried reviewed head with the ID of the newest visual record of `head` and it (by the time
    and the ID, as `review_columns` orders them), which the review columns compare with the newest record of the
    moment."""
    found: list[dict[str, str]] = []
    for base in carried:
        named = [record for record in records if record.head == head and record.visual.base == base]
        if named:
            newest = max(named, key=lambda record: (record.at, record.id))
            found.append({"base": base, "record": str(newest.id)})
    return found
