"""The hub's own judgement of a pull request's title and text in the assignment of `GET /v1/device/pr-watch`
(`agent_hub.contexts.watch`, "The state from the hub's reader"; pull request #3054).

The watching device judged the title and text of a covered pull request again on every move of its head, its base, the
base tip or GitHub's `updated_at`, and each judgement may read the rule's files, the count and the list of the changed
files at GitHub. The hub judges the same text under the same rule already, in the facts it builds for auto-merge
(`agent_hub.automerge.hubfacts`, the facts `wording` and `summary_both`), so the assignment names that judgement where
it holds. Both facts count: a missing summary block holds no merge, so `wording` alone stays true, but the task is told
of it (ADR-702, amendment of 2026-12-26):

- **Kept** (`text_kept` true, `served`): the facts are `hubfacts.current` - built for exactly the current head without a
  failure, at most `hubfacts.MAX_AGE_S` ago and after the reader's newest change of the pull request, its base tip
  among them -, name the pull request's base, were judged with the current version of the text check
  (`hubfacts.TEXT_CHECK`) and say that the title and text keep the rule. The device reports the empty list of codes
  under the hub's mark and reads nothing.
- **Broken**: the same facts say that they do not. The facts name no codes, and the notice of a broken text needs them,
  so the device reads and judges as before.
- **Outstanding** (`awaited`): the hub builds facts of the pull request (a row without a failure) that are not
  `current` yet. The hub does not ask for the judgement while it is at most `hubfacts.LATE_S` since GitHub's newest
  change of the pull request, or while only something else than the pull request moved since a judgement at most
  `hubfacts.MAX_AGE_S` ago (the base tip, or a check): the build answers for it. Past that the device reads as before.
- Every other state - no facts, a failed build, an outdated row of the reader - asks the device as before.

`changed_files` is the reader's count of the changed files, named only when it counted them for the current head
(`hub.core_pull.changed_files_head`), so a judgement the device makes while GitHub has not counted them needs no read
of its own for the count.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from agent_hub.automerge import hubfacts
from agent_hub.pulls.device_pull import SKEW_S

COLUMNS = (
    "w.text_at, cp.changed_files, cp.changed_files_head, cp.changed_at, f.base_ref, f.head_sha, f.wording,"
    " f.failure, f.built_at, f.source_read_at"
)
"""The columns of an assignment row this module reads, after `watch.END_COLUMNS` (`Judged`)."""
WIDTH = 10
JOIN = (
    " LEFT JOIN LATERAL (SELECT f.base_ref, f.head_sha, f.failure, f.built_at, f.source_read_at,"
    f" CASE WHEN f.head_sha = cp.head_sha AND f.facts ->> '{hubfacts.TEXT_CHECK}' = '{hubfacts.TEXT_VERSION}'"
    " THEN (f.facts ->> 'wording')::boolean"
    " AND (f.facts ->> 'summary_both')::boolean END AS wording"
    " FROM hub.core_pull_facts f WHERE f.repo_id = cp.repo_id AND f.number = cp.number AND cp.state = 'open'"
    " LIMIT 1) f ON true"
)
"""The kept facts of an open pull request by their key, with nothing of them but whether the text keeps the whole rule:
the facts `wording` (nothing broken holds a merge) and `summary_both` (every required summary block is there) together.
Null, no judgement, for facts another version of the text check judged (`hubfacts.TEXT_CHECK`)."""


@dataclass(frozen=True)
class Judged:
    """`COLUMNS` of one assignment row, in their order."""

    text_at: datetime | None
    changed_files: int | None
    changed_files_head: str | None
    changed_at: datetime | None
    base_ref: str | None
    head_sha: str | None
    wording: bool | None
    failure: str | None
    built_at: datetime | None
    source_read_at: datetime | None


def _verdict(judged: Judged, head_sha: str, base: str, now: datetime) -> bool | None:
    """Whether the title and text keep the rule by facts that are current, None without such facts; what the build says
    of the rows of the heavy runs (`hubfacts.fresh`) has no part in it. The reader of a row the assignment serves is
    `ok` without an error or a failure (`watch.PULL_STATE`)."""
    row = (
        head_sha,
        judged.head_sha,
        judged.wording,
        judged.failure,
        judged.built_at,
        judged.source_read_at,
        judged.changed_at,
        "ok",
        None,
        None,
    )
    return judged.wording if judged.base_ref == base and hubfacts.current(row, now) else None


def awaited(judged: Judged, updated: datetime, now: datetime) -> bool:
    """Whether the hub's own build answers for the title and text soon (module docstring, "Outstanding")."""
    if judged.built_at is None or judged.failure is not None:
        return False
    if now < updated + timedelta(seconds=hubfacts.LATE_S):
        return True
    at = judged.text_at
    untouched = at is not None and updated + timedelta(seconds=SKEW_S) <= at
    return untouched and at is not None and now < at + timedelta(seconds=hubfacts.MAX_AGE_S)


def served(columns: Sequence[Any], *, head_sha: str, base: str, updated: datetime, now: datetime) -> dict[str, Any]:
    """What the item's `pull` of an open pull request whose title and text are due takes from a current row of the
    reader (module docstring): `text_kept`, else `text_due` false while the hub's build is outstanding, and
    `changed_files`."""
    judged = Judged(*columns)
    found: dict[str, Any] = {}
    if judged.changed_files is not None and judged.changed_files_head == head_sha:
        found["changed_files"] = judged.changed_files
    verdict = _verdict(judged, head_sha, base, now)
    if verdict is True:
        found["text_kept"] = True
    elif verdict is None and awaited(judged, updated, now):
        found["text_due"] = False
    return found
