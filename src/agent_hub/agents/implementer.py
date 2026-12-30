"""The agent program of the implementer of a pull request, which its Review 1 runs too (KONZEPT E-104, ADR-4487).

The implementer and Review 1 of a pull request always run the same agent program. A `subagent.request` with the rights
profile `review` that names no model is a Review 1: Review 2 always names its model (ADR-1882). Its child runs the
program of the implementer and takes no part in the choice among the programs (`agent_hub.agents.choice.for_child`),
which could give it the other one.

- **Only a task whose program the hub chose** can have an implementer on another program than its own: every subagent of
  a task whose program was named runs that program (ADR-1027 section 5), so its reviewer does as well.
- **The pull request** is a fact of the registration (`ReviewPull`, contracts/changes/REVIEW-1-PULL.md): its opaque tags
  under the key epochs of the workgroup, as every link and involvement row names it (ADR-650).
- **The implementer** (`program_of`) of a named pull request is the session that pushed to it last, by its involvement
  rows (`hub.pr_involvement`, role `pushed`, the partial index `pr_involvement_pushed`), of whichever task of the
  workgroup. A device reports such a row up to a poll later, so the task's last push counts while it is younger than
  `UNTOLD` and has no row yet. A device that never read, opened or merged the base into the pull request reports none
  at all: where the named one is the only pull request linked to the task, the push counts for it however old it is.
  A reviewer never pushes, its rights profile refuses it.
- **Without a named pull request**, or for one nobody of the workgroup is known to have pushed to, it is the session of
  the task that pushed last, however long ago (the partial index `operation_task_pushed`), else the requesting one.
- **Last** is the push that ended last, in both reads: of pushes that overlap, the end decides which state the branch
  has (`COALESCE(finished_at, created_at)`, the `at` of an involvement row).
- **The child** runs its task's program (`TASKS`) or gets a combination of its own with the other program and the access
  kind of the task (`agent_hub.agents.choice.on_program`). It waits for a device of that program instead of changing to
  the other one, and so does its next attempt (`agent_hub.sessions.child_retry`).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Annotated, Any
from uuid import UUID

import psycopg
from pydantic import Field

from agent_hub.agents import pinning
from agent_hub.agents.review_child import PROFILE
from agent_hub.auth.fields import B64u32, Strict

Connection = psycopg.Connection[Any]
MAX_EPOCH = 2**31 - 1
MAX_TAGS = 65
"""The tags of one pull request a registration names at most: the current key epoch's and 64 others', as a link's
(`agent_hub.contexts.same.ALIASES_MAX`)."""
UNTOLD = timedelta(minutes=2)
"""How long a push without an involvement row counts for the named pull request: a device reports its pushes every 15
seconds (`agent_runner.contexts.tasks.POLL_S`). A push of a branch without a pull request never gets a row, and neither
does one of a device that does not know the branch's pull request (`agent_runner.contexts.store.pull_of_branch`)."""
SOLE_LINKS = MAX_TAGS + 1
"""The links of the task read to tell that it has no other pull request than the named one: one more than one pull
request can have, so another one is always among them."""
PROGRAM_SQL = (
    "WITH last AS (SELECT o.id, o.session_id, COALESCE(o.finished_at, o.created_at) AS at FROM hub.operation o"
    " WHERE o.task_id = %(task)s AND o.type = 'github.push' AND o.state IN ('accepted', 'executing', 'succeeded')"
    " ORDER BY COALESCE(o.finished_at, o.created_at) DESC, o.id DESC LIMIT 1),"
    " told AS (SELECT i.session_id, i.at FROM unnest(%(epochs)s::integer[], %(tags)s::text[]) AS p(epoch, tag)"
    " CROSS JOIN LATERAL (SELECT v.session_id, v.at FROM hub.pr_involvement v WHERE v.wg_id = %(wg)s"
    " AND v.epoch = p.epoch AND v.tag = p.tag AND v.role = 'pushed' ORDER BY v.at DESC, v.id DESC LIMIT 1) i"
    " ORDER BY i.at DESC LIMIT 1),"
    " untold AS (SELECT l.session_id FROM last l WHERE (l.at > %(untold)s OR (SELECT bool_and(k.mine) FROM"
    " (SELECT EXISTS (SELECT 1 FROM unnest(%(epochs)s::integer[], %(tags)s::text[]) AS p(epoch, tag)"
    " WHERE p.epoch = o.epoch AND p.tag = o.tag) AS mine FROM hub.pr_link o WHERE o.task_id = %(task)s"
    f" LIMIT {SOLE_LINKS:d}) k))"
    " AND NOT EXISTS (SELECT 1 FROM hub.pr_involvement v WHERE v.id = l.id)"
    " AND NOT EXISTS (SELECT 1 FROM told t WHERE t.at > l.at))"
    " SELECT COALESCE(sc.agent_program, tc.agent_program) FROM hub.session s"
    " LEFT JOIN hub.task_combination tc ON tc.task_id = s.task_id"
    " LEFT JOIN hub.session_combination sc ON sc.session_id = s.id"
    " WHERE s.id = COALESCE((SELECT u.session_id FROM untold u), (SELECT t.session_id FROM told t),"
    " (SELECT l.session_id FROM last l), %(asking)s)"
)
"""The program of the implementer (module docstring): its own combination before the one of its task, null for a session
of a task without one. Every part is one row of an index (`operation_task_pushed`, per tag `pr_involvement_pushed`, and
primary keys) or at most `SOLE_LINKS` of one (`pr_link_task`), so the statement stays bounded in a task and a pull
request of any size (ADR-1191)."""


class PullTag(Strict):
    """The tag of the pull request under one key epoch of the workgroup (`crypto.pr_link_tag`)."""

    epoch: Annotated[int, Field(ge=1, le=MAX_EPOCH)]
    tag: B64u32


class ReviewPull(Strict):
    """`review_pull` of a registration of `subagent.request`: the pull request a Review 1 is for (module docstring)."""

    tags: Annotated[list[PullTag], Field(min_length=1, max_length=MAX_TAGS)]


@dataclass(frozen=True)
class OnTask:
    """The Review 1 runs its task's own program: nothing is stored for it, and the hub chooses no other one."""


TASKS = OnTask()


def names_none(profile: str | None, model: object) -> bool:
    """The request is a Review 1 without a model (module docstring)."""
    return profile == PROFILE and model is None


def program_of(
    connection: Connection, *, wg: UUID, task: UUID, asking: UUID, pull: ReviewPull | None, now: datetime
) -> str:
    """The agent program of the implementer of `pull`, for a request of the session `asking` of `task`."""
    tags = [] if pull is None else pull.tags
    values = {
        "task": task,
        "wg": wg,
        "asking": asking,
        "epochs": [place.epoch for place in tags],
        "tags": [place.tag for place in tags],
        "untold": now - UNTOLD,
    }
    row = connection.execute(PROGRAM_SQL, values).fetchone()
    assert row is not None  # sessions are never deleted, and the caller read the asking one
    return pinning.FIRST.program if row[0] is None else str(row[0])
