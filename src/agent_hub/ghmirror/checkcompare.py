"""The comparison of S4's mirror with the pull reader's checks and CI state (ADR-2032 section 3.7, plan section 8 "S4").

Two subjects beside S3a's `pull` and `review`, walked by `agent_hub.ghmirror.compare` the same way (pages by the
reader's primary key, the result kept in `hub.gh_compare`, each change of a row's cause to a difference counted in
`hub.gh_count` on its UTC day), while the switch `github_mirror_checks_model` is on:

**`check`**, a row of `hub.core_check` (a check suite, a check run or a commit status the reader keeps for a head, from
its reads and from its webhook hand-off) against the mirror: a suite or a run by GitHub's ID (`gh_check_suite`,
`gh_check_run`), a status by repository, commit and context (`gh_status`). The rows the merge facts keep for a merge
commit (`agent_hub.automerge.hubfacts`, the list GitHub answers without `filter`, which is `latest`) are rows of
`hub.core_check` too, so they are compared the same way.

- `equal`: the head commit, the status and the conclusion agree (a status's state is the reader's conclusion,
  `pending` none);
- `repository_unknown`, `not_projected`: as for S3a (no delivery of the object since the hook);
- a difference: `tie` while the mirror's object has an open reason `tie`; else by the order of the fact: for a status
  the higher status ID is the newer fact, for a run the higher rank of its status, then the later time; `mirror_behind`
  when the reader's fact is the newer one, `core_behind` when the mirror's is, `projection` when neither is.

**`ci`**, the CI state of a row of `hub.core_pull` (`ci`, `ci_counts`) against `hub.gh_ci_head` of its repository and
head commit. Its result is kept under a name-based UUID of the row's ID (`ci_key`), since `hub.gh_compare` keys S3a's
`pull` result by that ID.

- `equal`: the state and the counts agree, or the reader has `none` and the mirror no row;
- `repository_unknown`; `not_projected`: the mirror holds no CI state of that commit;
- a difference: `tie` while a counted run or status has an open reason (`unsettled`); `rule_all` when the reader's
  state equals the mirror's rollup of every run (`ci_all`) - the two rules of "the latest check run of a name" differ
  there, which is what this comparison has to settle before a consumer uses either; else `mirror_behind` when the mirror
  counts fewer runs and statuses than the reader, `core_behind` when more, `projection` when as many.

**The sender of a status against its creator** (plan section 11, F9): the reader keeps no creator of a status, and no
other stored source of the hub does; the comparison needs the read of a status by key, which S6 builds. `gh_status`
keeps the sender (`sender_id`, `sender_login`), and `sender_cause` is the rule S6 calls with the creator it reads.
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from typing import Any
from uuid import UUID

from agent_hub.ghmirror.checks import RANK

CI_NAMESPACE = UUID("01a2a2bb-3bcb-7ec3-9d22-0000000000c1")
"""The namespace of the keys of the `ci` results in `hub.gh_compare` (`ci_key`)."""
_REPO = (
    " LEFT JOIN LATERAL (SELECT m.id FROM hub.gh_repo m WHERE m.full_name = r.full_name"
    "   ORDER BY m.as_of DESC LIMIT 1) m ON true"
)
_TIE = (
    "EXISTS (SELECT 1 FROM hub.gh_sync_reason s WHERE s.kind = {kind} AND s.object_id = {object}"
    " AND s.closed_at IS NULL AND s.cause = 'tie')"
)
CHECKS = (
    "SELECT c.id, c.kind, c.head_sha, c.status, c.conclusion, c.github_id, COALESCE(c.updated_at, c.completed_at,"
    " c.started_at), m.id IS NOT NULL, g.found, g.head_sha, g.status, g.conclusion, g.github_id, g.as_of, g.tie"
    " FROM hub.core_check c JOIN hub.core_repo r ON r.id = c.repo_id" + _REPO + " LEFT JOIN LATERAL ("
    "   SELECT true AS found, u.head_sha, u.status, u.conclusion, u.id AS github_id, u.as_of,"
    + _TIE.format(kind="'check_run'", object="u.id")
    + " AS tie FROM hub.gh_check_run u WHERE c.kind = 'check_run' AND u.id = c.github_id"
    "   UNION ALL SELECT true, u.head_sha, u.status, u.conclusion, u.id, u.as_of,"
    + _TIE.format(kind="'check_suite'", object="u.id")
    + " FROM hub.gh_check_suite u WHERE c.kind = 'check_suite' AND u.id = c.github_id"
    "   UNION ALL SELECT true, u.sha, CASE WHEN u.state = 'pending' THEN 'pending' ELSE 'completed' END,"
    "   NULLIF(u.state, 'pending'), u.id, u.as_of,"
    + _TIE.format(kind="'status'", object="u.id")
    + " FROM hub.gh_status u WHERE c.kind = 'status' AND u.repository_id = m.id AND u.sha = c.head_sha"
    "   AND u.context = c.name) g ON true"
    " WHERE c.id > %s ORDER BY c.id LIMIT %s"
)
"""A page of `hub.core_check` with the mirror's fact of each row, by GitHub's ID or the status's primary key."""
CIS = (
    "SELECT c.id, c.ci, c.ci_counts, m.id IS NOT NULL, h.ci, h.ci_counts, h.ci_all, h.unsettled, h.runs + h.statuses"
    " FROM hub.core_pull c JOIN hub.core_repo r ON r.id = c.repo_id" + _REPO + " LEFT JOIN hub.gh_ci_head h"
    " ON h.repository_id = m.id AND h.head_sha = c.head_sha"
    " WHERE c.id > %s ORDER BY c.id LIMIT %s"
)
"""A page of `hub.core_pull` with the mirror's CI state of each row's head, by `gh_ci_head`'s primary key."""
STATEMENTS = (CHECKS, CIS)
"""The comparison's statements of S4 beside `compare.STATEMENTS`; `tests/platform/hub/ghmirror/test_checks_timing.py`
times each."""


def ci_key(core_pull_id: object) -> UUID:
    """The key of the `ci` result of a row of `hub.core_pull` in `hub.gh_compare` (module docstring)."""
    return uuid.uuid5(CI_NAMESPACE, str(core_pull_id))


def _rank(status: object) -> int:
    return RANK.get(str(status), -1)


def check_cause(row: Sequence[Any]) -> tuple[str, tuple[str, ...]]:
    """The cause and the differing fields of one row of `CHECKS` (module docstring)."""
    if not row[8]:
        return ("not_projected" if row[7] else "repository_unknown"), ()
    names = ("head_sha", "status", "conclusion")
    theirs, ours = (row[2], row[3], row[4]), (row[9], row[10], row[11])
    differ = tuple(name for name, a, b in zip(names, theirs, ours, strict=True) if a != b)
    if not differ:
        return "equal", ()
    if row[14]:
        return "tie", differ
    if row[1] == "status":
        core_key: tuple[Any, ...] = (int(row[5]),)
        mirror_key: tuple[Any, ...] = (int(row[12]),)
    else:
        core_key = (_rank(row[3]), row[6])
        mirror_key = (_rank(row[10]), row[13])
        if core_key[1] is None or mirror_key[1] is None:
            core_key, mirror_key = core_key[:1], mirror_key[:1]
    if mirror_key < core_key:
        return "mirror_behind", differ
    if mirror_key > core_key:
        return "core_behind", differ
    return "projection", differ


def ci_cause(row: Sequence[Any]) -> tuple[str, tuple[str, ...]]:  # noqa: PLR0911 - one return per cause
    """The cause and the differing fields of one row of `CIS` (module docstring)."""
    if not row[3]:
        return "repository_unknown", ()
    if row[4] is None:
        return ("equal", ()) if row[1] == "none" else ("not_projected", ())
    theirs, ours = dict(row[2] or {}), dict(row[5] or {})
    differ = tuple(name for name, same in (("ci", row[1] == row[4]), ("ci_counts", theirs == ours)) if not same)
    if not differ:
        return "equal", ()
    if row[7]:
        return "tie", differ
    if row[1] == row[6] and row[1] != row[4]:
        return "rule_all", differ
    core_total, mirror_total = sum(int(value) for value in theirs.values()), int(row[8])
    if mirror_total < core_total:
        return "mirror_behind", differ
    if mirror_total > core_total:
        return "core_behind", differ
    return "projection", differ


def sender_cause(sender_login: str | None, creator_login: str | None) -> str:
    """The rule for the sender of a status against its creator (F9), for the read of S6 that holds the creator:
    `equal`, `sender_unknown` (the delivery named none), `creator_unknown` (the read named none) or `differs`."""
    if sender_login is None:
        return "sender_unknown"
    if creator_login is None:
        return "creator_unknown"
    return "equal" if sender_login.lower() == creator_login.lower() else "differs"
