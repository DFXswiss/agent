"""Whether a pull request may leave draft: the hub's decision (ADR-1298, WP-29b item RG-01 of ADR-1932; check H3e of
`agent_hub.operations.register`).

The owner's rule of 2026-12-21 (ADR-1932): "sowas hat nichts auf einem runner software verloren, runner sind lim vm
runner, sie lassen eine lim vm laufen". A runner decides nothing about Ready and writes no Ready: when a session asks
for `github.update_pull_request` with `draft` false on a pull request that is a draft, its runner names the target in
plaintext (`ready_target`, `contracts/api/device-operations.request.json`), because the hub never sees the parameters:
`wanted` true with the repository, the number, the head its pre-check read, the pull request's link tag
(`crypto.pr_link_tag` under the workgroup's epoch, as `merge_target` of ADR-1905 names it) and - a fact, never a
decision - the GitHub account the operation acts as (`actor`, its user ID and login, where the runner knows it). Every
other
`github.update_pull_request` names `wanted` false and passes this check. Such a runner announces the feature
`ready.hub` (`READY_HUB`, `agent_hub.device.features`).

The check is gated on that feature, so the hub and the runners may be released in any order (ADR-1932: a hub release
never needs a runner release; `compat.FACTS` `GATED`): the registration of a runner that did not announce it and names
no `ready_target` - every release without the raise file `ADR-1939.json`, which still decides Ready with its own rule
on the device - passes when its runner is of version `policy.GATE_WORK_MINIMUM` (7) or later, whose own Ready rule takes
the hub's Review 2 model (`review2_models`, ADR-1882). From a runner below that version, or of an unknown version, it is
`rejected` with `RUNNER_OUTDATED` (`refuses_below_gate_work`, ADR-1932 amendment of 2026-12-22 "The gates are
central", point 3): such a runner's own Ready rule would judge Review 2 with the base's `review2_model`, and its
parameter `draft` is sealed, so every `github.update_pull_request` of its sessions is refused, a change of a title or a
text too; the device must be updated (`agent_hub.device.runner_version.MINIMUM` stays 6, so its VM work goes on). The
version comes with the features of the registration's one read of the device (`features.features_and_version`), no
statement of its own. For a runner that announced `READY_HUB`, the hub decides from its own facts (`decide`, in this
order; ADR-1191: indexed statements of one pull request, no GitHub call in the request path):

- registered without `ready_target`: `MISSING` (`params_invalid`, the check's own code, as for `review_once`), fail
  closed - such a runner writes no Ready, and none could be decided;
- the pull request the runner names in plaintext is no pull request of a listed, coordinated repository of the task's
  organization that the session's task works on by the hub's own records (`OWN`, as H3d reads it,
  `agent_hub.merging.requests.OWN`: a row of `hub.core_pull_task` of the task by its title or in a working role, under
  whatever key epoch its links were tagged - a key rotation never refuses a pull request linked before): the hub ties
  pull requests only in coordinated repositories, so `not_coordinated` when the repository is no listed, coordinated
  repository of the organization (`COORDINATED`) - the hub has no facts of it, so it never marks it ready -, else
  `not_own`, before any fact of it is read; the link tag the runner names decides nothing;
- the pull request is not open: `not_open`; its head is not the one the runner read: `stale_head`; the reader's row
  names no draft although the runner read one: `facts_unavailable` (an accepted answer always records an intent);
- no fresh facts of exactly that head and base (`prflow.facts.FactsAssessor`, the hub's own reads of ADR-1316 P5):
  `facts_unavailable`; the refusal asks for no build, the job `pulls.ready` builds them by itself (ADR-2939);
- the refusal of the facts (`refusal_of`, the rule of ADR-1298 as ADR-1905 left it: who asks is no condition, so the
  trusted `.github/pr-guard.json` refuses nothing, and a file that does not read built no facts: `facts_unavailable`):
  a person's draft hold as ADR-1905 reads it `draft_hold` (`hubfacts.READY_HOLD`: only a person's Ready ends it, and
  the draft events of the account the session acts as - `actor` - hold nothing, so a session takes its own pull
  request out of draft again; a timeline that did not read: `facts_unavailable`), a pull request that waits for a
  person `waits_for` (`agent_hub.personwaits`), an earlier pull request of the line `Merge order` that is still open
  `earlier_open`, a head that adds nothing to its base `no_change_yet` (all `agent_hub.automerge.holds`, whoever
  asks), a text without the English or German summary block
  its repository requires `summary_missing` (ADR-702, amendment of 2026-12-26; no merge asks it), Review 1 not clean
  `review1_missing`, the check of the rows of the heavy runs red or without a result the hub could read
  `checks_not_green` (ADR-3478; no other check), Review 2 with defects `review2_defects`, Review 2 not clean
  `review2_missing` (the hub's facts count Review 2 only with the model the hub decided for the base,
  `agent_hub.automerge.rules.policy.decide`);
- the hub cannot write for the organization now (`writes_for`: the organization has no available writer of the
  coordinator role, `prflow.live.WRITER`, ADR-1759 section 7): `hub_writer_unavailable`.

Outside the core repositories (docs/platform/pull-request-records.md, "The hub acts outside the core repositories"):
while the switch `pull_records_outside_hub` is on with `pull_records` and `pull_records_all_repositories`, a pull
request of a repository the organization does not list at all whose row the hub keeps (`hub.pull_record_pull`), of the
organization of the installation the hub reads with and in a repository that installation reaches
(`outside_ready.reached`, the process's `github_access.Scope` from memory, no statement), is decided from that row,
its review records and the hub's own read of it (`outside_decision`, `agent_hub.records.outside_ready`) instead of
`not_coordinated`; its reasons are those of that module, then `hub_writer_unavailable`. An accepted one marks the row
(`record`, `outside_ready.mark`) instead of recording an intent, and the hub's own writer marks it ready
(`agent_hub.records.outside_write`); the answer is `{accepted: true}` as for a core repository. With the switch off,
for a listed repository, for a pull request without a row, of another organization or in a repository the
installation does not reach, the answer stays `not_coordinated` as before; with the switch off with the same
statements.

A refusal is `rejected` with `CODE` (`rights_denied`, a code every runner knows) and answers its reason
(`ready_target: {refused}`), so the session reads `ready_rule=<reason>`. An accepted one records one `ready` intent of
the mode `hub` in `hub.core_pull_intent` (`record`, key `plan.intent_key` of the pull request, the head, `ready` and the
operation), which the hub's own writer carries out outside the request path (`agent_hub.prflow.ready`), and answers
`ready_target: {accepted: true}`. A repetition answers the same: accepted, or the reason the facts give then
(`replayed_reason`; `replayed` when they would pass now - the refusal stands, the session asks again).
"""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Annotated, Any, Final, Literal, cast
from uuid import UUID

import psycopg
from pydantic import Field, StringConstraints, field_validator

from agent_hub import github_access, repo_names
from agent_hub.auth.fields import B64u32, Strict
from agent_hub.automerge import hubfacts
from agent_hub.automerge.rules import draft_hold, policy
from agent_hub.crypto.ids import uuid7
from agent_hub.device.features import READY_HUB
from agent_hub.merging.executor import LEASE_SECONDS
from agent_hub.prflow import live, plan
from agent_hub.prflow import store as pull_store
from agent_hub.prflow.facts import FactsAssessor
from agent_hub.records import outside_ready
from agent_hub.sessions.effects import Effects

LOG = logging.getLogger("agent_hub.operations.readying")
LOGGED_MAX = 4096
"""The memory bound of `_LOGGED` (`tests/platform/fixed_limits.json`): at the bound it is emptied, which costs only a
line again."""
_LOGGED: dict[tuple[UUID, int], tuple[str, str]] = {}
"""Per pull request the head and the reason of its last line `ready not recorded` (`ordered`). Memory of this process
only."""
Connection = psycopg.Connection[Any]
TYPE = "github.update_pull_request"
CODE = "rights_denied"
MISSING = "params_invalid"
"""The refusal of a registration without `ready_target` from a device that announced `READY_HUB` (a broken runner of
this release, not an outdated one: the check's own code, as `review_once` of H3b, `agent_hub.compat`)."""
RUNNER_OUTDATED = "runner_outdated"
"""The refusal of a registration without `ready_target` from a runner below `policy.GATE_WORK_MINIMUM` or of an unknown
version (`refuses_below_gate_work`, module docstring): `agent_hub.compat.CODE`, which a device that does not know it
reads as `compat.fallback_for` of the type."""
FEATURE = READY_HUB
FIELD = "ready_target"
MODE = "hub"
"""The mode of a `ready` intent the hub's own writer carries out (`agent_hub.prflow.ready`)."""
KIND: Final[Literal["ready"]] = "ready"
ORDERED = "ready.ordered"
"""The signal of a session's recorded Ready after its commit, with `repo_id` and `number` (`tell`)."""
SUMMARY_MISSING = "summary_missing"
CHECKS_NOT_GREEN = "checks_not_green"
"""The reason while the check of the rows of the heavy runs is red, open or not judged (`Assessment.heavy_rows_open`,
`Assessment.heavy_rows_unjudged`, ADR-3478); a pull request outside the core repositories has it for every check
(`agent_hub.records.outside_ready`)."""
REASONS = (
    "not_own",
    "not_coordinated",
    "not_open",
    "stale_head",
    "facts_unavailable",
    "draft_hold",
    "waits_for",
    "earlier_open",
    "no_change_yet",
    SUMMARY_MISSING,
    "review_unreadable",
    "review1_missing",
    "review2_defects",
    "review2_missing",
    "hub_writer_unavailable",
    *outside_ready.REASONS,
    "replayed",
)
"""Every reason of a refusal (module docstring), in the order they are checked; `replayed` only for a repetition. The
reasons of a pull request outside the core repositories come from `agent_hub.records.outside_ready`."""
REPLAYED = "replayed"
OWNING_ROLES = ("created", "adopted", "pushed", "rebased", "resolved_conflicts", "asked")
"""The roles by which a task works on a pull request, as H3d takes them (`agent_hub.merging.requests.OWNING_ROLES`;
`tests/platform/hub/operations/test_readying.py` keeps both equal)."""
_OWNING = ", ".join(f"'{role}'" for role in OWNING_ROLES)
OWN = (
    "SELECT r.id FROM hub.core_repo r JOIN hub.core_pull p ON p.repo_id = r.id AND p.number = %(number)s"
    " WHERE r.org_id = %(org)s AND r.full_name = %(repo)s AND r.unlisted_at IS NULL AND r.coordinated"
    " AND EXISTS (SELECT 1 FROM hub.core_pull_task ct WHERE ct.repo_id = r.id AND ct.number = p.number"
    f" AND ct.task_id = %(task)s AND (ct.source = 'title' OR ct.role IN ({_OWNING})))"
)
"""The repository of the pull request the runner names when it is the session's task's own (H3d's
`agent_hub.merging.requests.OWN`): the organization's listed, coordinated repository of that name
(`core_repo_listed_name`) with the pull request (`core_pull`) and a row of the task by its title or in a working role
(`core_pull_task_pull`). It reads no link tag, so a key rotation (a new epoch) never refuses a pull request linked
before (Review 2 of #1939)."""
MARK = (
    "UPDATE hub.auto_merge_state s SET readied = %(head)s FROM hub.core_pull_task ct"
    " JOIN hub.pr_involvement i ON i.id = ct.id"
    " WHERE ct.repo_id = %(repo)s AND ct.number = %(number)s AND ct.task_id = %(task)s"
    " AND s.wg_id = i.wg_id AND s.epoch = i.epoch AND s.tag = i.tag"
)
"""The auto-merge state of every link of the task's pull request names the head readied, under whatever epoch each was
tagged (`core_pull_task_pull`, the involvement's primary key and the state's), as auto-merge's own Ready marks it."""
_PASSED = (
    "count(*) FILTER (WHERE EXISTS (SELECT 1 FROM hub.core_pull_intent_run u WHERE u.org_id = i.org_id"
    f" AND u.key = i.key AND u.outcome ~ '{pull_store.READY_PASSES}'))"
)
"""Of the hub Readies `i` those that failed for a reason that passes by itself (`passes`), by the run's key."""
COUNT = (
    f"SELECT count(*), {_PASSED} FROM hub.core_pull_intent i WHERE i.repo_id = %s AND i.number = %s"
    " AND i.head_sha = %s AND i.kind = 'ready' AND i.mode = 'hub'"
)
"""The hub Ready intents of a head so far (`core_pull_intent_pull`), the number in the key of auto-merge's next one, and
how many of them failed for a reason that passes by itself, which are no attempt (`MAX_ATTEMPTS`)."""
_HEADS = "unnest(%s::uuid[], %s::int[], %s::text[]) AS k(repo, number, head)"
"""The heads of one report's links (`Looks`): repository, number and head SHA in three arrays of one order."""
COUNTS = (
    f"SELECT k.repo, k.number, k.head, c.n FROM {_HEADS} CROSS JOIN LATERAL"
    f" (SELECT count(*) - {_PASSED} AS n FROM hub.core_pull_intent i"
    " WHERE i.repo_id = k.repo AND i.number = k.number AND i.head_sha = k.head AND i.kind = 'ready'"
    " AND i.mode = 'hub') c"
)
"""The attempts of every given head by `COUNT` in one statement (`attempts_many`, one probe of `core_pull_intent_pull`
each)."""
NEWEST = (
    f"SELECT k.repo, k.number, k.head, n.recorded_at, n.outcome, n.claimed_at, n.written, n.passed FROM {_HEADS}"
    " CROSS JOIN LATERAL (SELECT i.recorded_at AS recorded_at,"
    " (SELECT r.outcome FROM hub.core_pull_intent_run r WHERE r.org_id = i.org_id AND r.key = i.key"
    "   AND r.outcome <> 'claimed' LIMIT 1) AS outcome,"
    " (SELECT max(r.ran_at) FROM hub.core_pull_intent_run r WHERE r.org_id = i.org_id AND r.key = i.key)"
    " AS claimed_at,"
    " EXISTS (SELECT 1 FROM hub.core_pull_intent d JOIN hub.core_pull_intent_run w ON w.org_id = d.org_id"
    "   AND w.key = d.key AND w.outcome = 'done' WHERE d.repo_id = i.repo_id AND d.number = i.number"
    "   AND d.head_sha = i.head_sha AND d.kind = 'ready' AND d.mode = 'hub') AS written,"
    " (SELECT count(*) FROM hub.core_pull_intent d JOIN hub.core_pull_intent_run w ON w.org_id = d.org_id"
    f"   AND w.key = d.key AND w.outcome ~ '{pull_store.READY_PASSES}' WHERE d.repo_id = i.repo_id"
    "   AND d.number = i.number"
    "   AND d.head_sha = i.head_sha AND d.kind = 'ready' AND d.mode = 'hub') AS passed"
    " FROM hub.core_pull_intent i WHERE i.repo_id = k.repo AND i.number = k.number AND i.head_sha = k.head"
    " AND i.kind = 'ready' AND i.mode = 'hub' ORDER BY i.recorded_at DESC, i.id DESC LIMIT 1) n"
)
"""The newest hub Ready of each given head with its outcome and the time of its newest run row, if it ran at all,
whether any hub Ready of the head was written and how many failed for a reason that passes by itself (`failed_many`):
one statement for all heads of a report, a head without a hub Ready absent (ADR-1191, #1939: per link it was one round
trip of the report each)."""
DRAFTED_AGAIN = (
    "SELECT EXISTS (SELECT 1 FROM hub.core_pull_change c WHERE c.repo_id = %(repo)s AND c.number = %(number)s"
    " AND c.kind = 'draft' AND c.to_value = 'true' AND c.at > (SELECT max((SELECT max(r.ran_at)"
    " FROM hub.core_pull_intent_run r WHERE r.org_id = i.org_id AND r.key = i.key AND r.outcome = 'done'))"
    " FROM hub.core_pull_intent i WHERE i.repo_id = %(repo)s AND i.number = %(number)s AND i.head_sha = %(head)s"
    " AND i.kind = 'ready' AND i.mode = 'hub'))"
)
"""The reader recorded that the pull request became a draft again after the last written hub Ready of the head ended
(`_paced`; `core_pull_change_cycle`, `core_pull_intent_pull`, the run's key); false without a written one."""
SHOWN = (
    "SELECT p.repo_id, p.number, p.org_id, r.full_name, p.head_sha, p.state, p.draft"
    " FROM unnest(%s::uuid[], %s::int[]) AS k(repo, number)"
    " JOIN hub.core_pull p ON p.repo_id = k.repo AND p.number = k.number JOIN hub.core_repo r ON r.id = p.repo_id"
    " WHERE r.unlisted_at IS NULL AND r.coordinated AND r.full_name IS NOT NULL"
)
"""The reader's row of each given pull request as the Ready reads of a report need it (`Shown`): the conditions of
`prflow.store.read_pull` (a listed, coordinated repository), without the history `read_pull` also reads; one statement
for all of a report's pull requests (`core_pull_repo_id_number_key`)."""
COORDINATED = "SELECT 1 FROM hub.core_repo WHERE org_id = %s AND full_name = %s AND unlisted_at IS NULL AND coordinated"
"""The runner's plaintext repository is a listed, coordinated repository of the task's organization (`decide`: a pull
request that is not the task's own is `not_coordinated` when it is not, else `not_own`); the name as `OWN` compares it,
one probe of `core_repo_listed_name` (`org_id`, `full_name`)."""
EXPIRED, UNSETTLED, ORPHANED = "expired", "unsettled", "orphaned"
"""The outcomes of `failed` besides a run's own: never run within `store.LIVE_WINDOW`; claimed without an outcome for
longer than `CLAIM_WINDOW` while the reader's row still shows the draft at that head; no hub Ready of the head at all
although auto-merge marks it readied, while the hub can write it now."""
CLAIM_WINDOW = timedelta(seconds=LEASE_SECONDS)
"""How long a claimed Ready may go without its outcome: the merge executor's lease of a claimed write
(`merging.executor.LEASE_SECONDS`, reused - the writer's one call ends long before, `github_writer.TIMEOUT_SECONDS`).
After it, a claim whose pull request the reader still shows as a draft at that head counts as failed (`UNSETTLED`),
Review 2 of #1939."""
MAX_ATTEMPTS = 3
"""The most hub Ready intents auto-merge records for one head (as `automerge.store.MAX_REFUSALS` bounds merges): after
that many ended without the write, it wants no further one for the head and tells the task once
(`automerge.store._ready_failed`); a session may still ask with H3e. A Ready that failed for a reason that passes by
itself (`passes`) is none of them: the next one waits after it as in `prflow.live` (`plan.unsent_wait`)."""
RECORDED, NO_WRITER, NOT_NOW, EXHAUSTED, HELD = "recorded", "no_writer", "not_now", "exhausted", "held"
"""The outcomes of `ordered`: the intent recorded; nothing recorded because the hub cannot write for the organization
now; nothing recorded because the reader's row or the hub's facts do not allow Ready of that head now; nothing recorded
because the head had its `MAX_ATTEMPTS` hub Ready intents already; nothing recorded because a person's draft hold
stands, which only a person's Ready ends (auto-merge tells the task once per head, `automerge.store._readied`)."""
FINAL = "final"
"""The outcome of `ordered` for a `paced` caller alone: nothing recorded because the hub wrote a Ready of the head and
the reader recorded no change back to draft since (`_paced`)."""
PERSON_GOES_ON = {HELD: "draft_hold", EXHAUSTED: "attempts_exhausted", FINAL: "ready_final"}
"""The outcomes of `ordered` after which the hub records no further Ready of the head by itself, with the reason the
hub's own pass audits (`automerge.unlinked`): a person or a session marks the pull request ready."""


class ReadyPull(Strict):
    """The pull request as its link tag (as `merge_target.pull` of ADR-1905)."""

    epoch: Annotated[int, Field(ge=1, le=2**31 - 1)]
    tag: B64u32


class ReadyActor(Strict):
    """The GitHub account the operation acts as (module docstring): a fact the runner names, never a decision."""

    id: Annotated[int, Field(ge=1, le=2**53)]
    login: Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9-]{1,39}(\[bot\])?$")]


class ReadyFacts(Strict):
    """`ready_target` of a registration (module docstring)."""

    wanted: bool
    actor: ReadyActor | None = None
    repo: Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9._-]{1,100}/[A-Za-z0-9._-]{1,100}$")] | None = None
    number: Annotated[int, Field(ge=1, le=2**31 - 1)] | None = None
    head_sha: Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{40}([0-9a-f]{24})?$")] | None = None
    pull: ReadyPull | None = None

    @field_validator("repo")
    @classmethod
    def _lowered(cls, repo: str | None) -> str | None:
        """The repository in lower case, as `hub.core_repo.full_name` keeps it (its CHECK): the runner names it as
        GitHub writes it (`DFXswiss/agent`), and `OWN` and `COORDINATED` compare it with the column as it is, so the
        index `core_repo_listed_name` serves them (ADR-1191)."""
        return None if repo is None else repo_names.present(repo)

    def complete(self) -> bool:
        """`wanted` names every field of the target; `wanted` false names none."""
        named = (self.repo, self.number, self.head_sha, self.pull)
        if not self.wanted:
            return self.actor is None and all(part is None for part in named)
        return all(part is not None for part in named)

    def own(self) -> int | None:
        """The account the session acts as, whose draft events hold nothing (ADR-1905 section 1); None unnamed."""
        return None if self.actor is None else self.actor.id


@dataclass(frozen=True)
class Decision:
    """The hub's decision on one Ready (module docstring): the code and reason of a refusal, or the pull request and
    head an accepted one records its intent for (`pull` None: accepted with nothing to write)."""

    code: str | None = None
    reason: str | None = None
    pull: pull_store.Pull | None = None
    head_sha: str | None = None
    task: UUID | None = None
    """The session's task: `record` marks the auto-merge state of its links of the pull request `readied` for the head
    (`MARK`), so a Ready that ends without the write is told and wanted again like auto-merge's own (`failed`)."""
    own: int | None = None
    """The account the session acts as (`ReadyFacts.actor`), kept with the intent for the job's revalidation."""
    outside: outside_ready.Kept | None = None
    """The row of an accepted Ready outside the core repositories, which `record` marks instead of an intent."""


def refusal_of(  # noqa: PLR0911 - one rule, its codes in their order
    assessment: plan.Assessment, own: int | None = None
) -> str | None:
    """The reason the hub's facts of exactly the head refuse Ready (module docstring), None when they allow it: only
    the rule of ADR-1298 as ADR-1905 left it on the device (who asks is no condition) -, no person's hold as ADR-1905
    reads it (`ready_hold` exactly `none` for the account `own` the session acts as, whose draft events hold nothing:
    a person's `convert_to_draft` newer than a person's Ready is `draft_hold`, and only a person's Ready ends it, never
    a review comment; a timeline that did not read, or kept facts that do not name it yet, `facts_unavailable`),
    nothing the pull request waits for (`Assessment.waits`: `waits_for`, `earlier_open`, `no_change_yet`), every summary
    block the repository requires in the text (`Assessment.summary_both`, else `summary_missing`), a Review 2 model the
    hub could decide (the approval policy loaded, else `review_unreadable` as develop's rule), Review 1, no open
    check of the rows of the heavy runs, whether red, open or not judged yet (`Assessment.heavy_rows_open`,
    `Assessment.heavy_rows_unjudged`, else `checks_not_green`, ADR-3478) and a clean Review 2
    of the head -, never another check or merge condition. Where Review 2 follows the merge
    (`Assessment.review2_after`), Review 1 is enough while no Review 2 of the head has defects
    (`Assessment.review2_holds`)."""
    hold = draft_hold.hold_for(assessment.ready_hold, own)
    if hold == "held":
        return "draft_hold"
    if hold != "none":
        return "facts_unavailable"  # a timeline that did not read, or facts built before the fact: read again
    if assessment.waits is not None:
        return assessment.waits  # a person, an earlier pull request that is still open or a first change
    if not assessment.summary_both:
        return SUMMARY_MISSING
    if assessment.review2_model_read is not True:
        return "review_unreadable"  # the approval policy did not load: no Review 2 model decided (develop's code)
    if assessment.review1 != "clean":
        return "review1_missing"
    if assessment.heavy_rows_open or assessment.heavy_rows_unjudged:
        return CHECKS_NOT_GREEN  # the rows of the heavy runs come before Review 2, and make a new head
    if assessment.review2_holds:
        return "review2_defects" if assessment.review2 == "defects" else "review2_missing"
    return None


READIED_BEFORE = (
    "SELECT k.repo, k.number, k.head, runs.head_sha, runs.start, runs.ran, runs.done, runs.ended, runs.key,"
    f" runs.unclear, runs.recorded FROM {_HEADS} CROSS JOIN LATERAL (SELECT i.head_sha, i.key,"
    " max(i.recorded_at) AS recorded, min(r.ran_at) AS start,"
    " max(r.ran_at) AS ran, coalesce(bool_or(r.outcome = 'done'), false) AS done,"
    f" coalesce(bool_or(r.outcome ~ '{pull_store.READY_UNCLEAR}'), false) AS unclear,"
    " coalesce(bool_or(r.outcome <> 'claimed'), false) AS ended"
    " FROM hub.core_pull_intent i LEFT JOIN hub.core_pull_intent_run r ON r.org_id = i.org_id AND r.key = i.key"
    " WHERE i.repo_id = k.repo AND i.number = k.number AND i.kind = 'ready' AND i.mode = 'hub'"
    " AND i.head_sha <> k.head AND i.recorded_at >= %s GROUP BY i.key, i.head_sha) runs"
    " ORDER BY k.repo, k.number, k.head, runs.head_sha, runs.done DESC,"
    " (runs.unclear OR (runs.start IS NOT NULL AND NOT runs.ended AND runs.start < %s)) DESC,"
    " (runs.start IS NOT NULL AND NOT runs.ended) DESC, runs.ran DESC NULLS LAST"
)
"""For each given head (one statement for all marked heads of a report, ADR-1191, #1939):
every hub Ready of each head of the pull request other than `head_sha`, recorded within twice `store.LIVE_WINDOW`
(an older one ran before the fallback's own bound; Review 1 of ed870a6: a bound of the index, so a generic plan never
reads the pull request's whole history; `core_pull_intent_pull`, the run's unique key), ranked per head. `revert`
takes the head the link marks readied (Review 1 of 72ab7f8: never another head's Ready) and of its Readies the one
`_judged` names (Review 1 of 3a898eb: a later Ready of the same head after a settled one is judged on its own). The
rank of each head: the Ready that wrote (`done`), else one that may have written (Review 1 of 72ab7f8, ADR-1298:
`failed` - an error the writer did not name -, `refused:github_5xx` - a gateway status after the mutation -, no answer
or none the hub could read (`prflow.store.READY_UNCLEAR`), or a claim older than `CLAIM_WINDOW` without an outcome,
`stuck` - the hub stopped after the write), else one still in flight (a younger claim), else the newest other (a clear
refusal, `stale`, or an intent not yet claimed). Its head, the time of its claim, the time of its newest row, whether
it wrote, whether it has an outcome at all, its key (the compensation's `detail.readied_key`), whether its outcome is
unclear, and when it was recorded."""
REVERT_RECORDED = (
    "SELECT i.key, bool_or(r.outcome = 'done'), bool_or(r.outcome <> 'claimed'),"
    " max(r.ran_at) FILTER (WHERE r.outcome <> 'claimed')"
    " FROM hub.core_pull_intent i LEFT JOIN hub.core_pull_intent_run r ON r.org_id = i.org_id AND r.key = i.key"
    " WHERE i.org_id = %s AND i.key = ANY(%s) GROUP BY i.key"
)
"""The compensations of the Readies of the marked head (`core_pull_intent_key`, the run's key), under either key of
each - the one of a Ready that named the newer head and the one of a Ready whose answer or outcome did not
(`prflow.ready.compensation`, Review 1 of 3879e59): each recorded one - by the job (`prflow.ready._reverted`) or by
an earlier fallback - with whether it was written (`done`), whether it has an outcome at all (Review 1 of 5e62e4d:
the task is told only of a compensation that happened) and when its outcome was recorded (the settlement of its
Ready, `_judged`, Review 1 of 07edfac). One statement for all keys (`_compensated`)."""
SEEN_READY = (
    "WITH h AS (SELECT min(c.at) AS at FROM hub.core_pull_change c WHERE c.repo_id = %(repo)s"
    " AND c.number = %(number)s AND c.kind = 'head' AND c.at >= %(start)s)"
    " SELECT EXISTS (SELECT 1 FROM hub.core_pull_change d, h WHERE d.repo_id = %(repo)s AND d.number = %(number)s"
    " AND d.kind = 'draft' AND d.at >= %(start)s AND ((d.to_value = 'false' AND d.at < COALESCE(h.at, 'infinity'))"
    " OR (d.at >= COALESCE(h.at, %(start)s) AND (d.to_value = 'true' OR d.at > %(until)s))))"
)
"""The pull request left draft by someone else's hand than the race of `revert` (`core_pull_change_cycle` for the draft
changes, `core_pull_change_head` for the head changes), from the hub's claim (`start`, the start of its write, so the
race's push during the write counts as the newer head): the reader saw it out of draft before it saw a newer head (the
head the hub readied left draft; a later push is a person's or a session's own), or - at or after the first newer head
- a draft change back to draft (whatever Ready followed it is a person's or a session's) or a draft change later than
`CLAIM_WINDOW` after the end of the hub's write (`until`). `hub.core_pull_change` names no actor; with the reader's
deliveries the race's own change to false comes right after the newer head. A reader that lags more than
`CLAIM_WINDOW` behind the write (a slow delivery, a reconciliation of 300 s) makes the race look like a person's Ready:
this fallback - only for a Ready whose answer named no head - then records nothing (ADR-1939 section 2). The `until`
heuristic is this fallback's alone: the job's own path from GitHub's answer takes the first change to false after the
Ready's claim as the race's own without any upper bound (`prflow.ready.DRAFT_SINCE`), so a lagging reader never ends
it."""
REVERT: Final[Literal["draft_hold"]] = "draft_hold"
"""The kind of the compensation intent (`revert`), which `prflow.live.GitHubWriter` writes as
`convertPullRequestToDraft` through `pull.lifecycle`, as its own `draft_hold`."""
REVERTED, SETTLED, OPEN = "reverted", "settled", "open"
"""`revert`'s answer: the compensation was written (tell the task once), nothing is to compensate or the compensation
ended without its write (conclusive), or it cannot be told yet (keep looking, bounded by `store.LIVE_WINDOW`)."""


def revert(
    connection: Connection,
    repo_id: UUID,
    number: int,
    head_sha: str,
    *,
    readied: str,
    now: datetime,
    looks: Looks | None = None,
) -> str:
    """The fallback compensation of a Ready that reached a newer head (ADR-1298: no unreviewed head may leave draft;
    Review 1 of #1939 and of 8340779). The job records the compensation itself from GitHub's answer to the Ready, or
    for a Ready whose outcome does not say whether it wrote (`prflow.ready._reverted`); this look from auto-merge's
    report serves an answer without the head, and tells the task (`automerge.store._reverted`) of either. `readied` is
    the head key the link's state marks readied (`hubfacts.head_key`, Review 1 of 72ab7f8): only a Ready of exactly
    that head counts, never another head's, and of its Readies the one `_judged` names: only the newest group of
    Readies whose lifetimes overlap counts - a Ready recorded after the earlier ones were settled (answered with its
    own head, or its compensation ended) is judged on its own (Review 1 of 3a898eb) -, of it the first one not settled
    yet, so a second Ready of the head is told from its own compensation; once all of the group are settled the answer
    is `REVERTED` when any compensation of the group was written and `SETTLED` only when none was (Review 1 of
    07edfac: two Readies in flight together, where the first one's compensation was written and the second one's
    ended `stale`, are told once as `REVERTED`).

    - `SETTLED` (conclusive): the pull request is closed or not in the reader's row, no hub Ready of the marked head is
      recorded within the window, it ended clearly without the write (`stale`, a refusal that is not unclear),
      the reader saw someone else's Ready (`SEEN_READY`), or the compensation ended without its write (`stale`,
      `refused:<code>`, `failed`); a Ready the job closed (`done`, `store.READY_UNCLEAR`) whose compensation
      `REVERT_RECORDED` finds under neither key (the job records it in the outcome's transaction for every answer with
      another head or none and every unclear outcome, so GitHub answered exactly the readied head: no race, Review 1 of
      c8ead03); also once the newest row of that Ready, or its record while it is not claimed yet, is older than
      `store.LIVE_WINDOW` while it still cannot be told.
    - A Ready that may have written (`store.READY_UNCLEAR`, a claim older than `CLAIM_WINDOW` without an
      outcome) counts as one that wrote without naming the head (Review 1 of 72ab7f8): it goes through the reader's
      checks below like `done`.
    - `REVERTED`: the compensation of that Ready and `head_sha` (`REVERT_RECORDED`) was written back to draft (`done`,
      Review 1 of 5e62e4d: the task is told only what happened).
    - `OPEN`: the Ready is recorded but not claimed yet, or still in flight (a claim younger than `CLAIM_WINDOW`), the
      reader's row does not show `head_sha` yet,
      or still shows the draft (the delivery of the push came before the one of the Ready), or the compensation is
      recorded - by the job, or now, only for a claim older than `CLAIM_WINDOW` the job has not closed yet (before
      `prflow.ready._unsettled` runs): one `draft_hold` intent of the mode `hub` for `head_sha`, keyed as an unclear
      one (`prflow.ready.compensation`, so once, whatever head a later push brought) - and has no outcome yet: looked
      at again on the next report.

    At most four indexed statements (`SHOWN`, `READIED_BEFORE`, `REVERT_RECORDED`, and `SEEN_READY` before a record),
    only for a link whose state marks another head readied than its current one; a report reads them once for all of
    its links (`looks`, `Looks.revert`)."""
    mark = (*_head(repo_id, number, head_sha), str(readied))
    if looks is not None:
        return looks.revert(connection, mark, now)
    return cast(str, _reverts(connection, [mark], now, write=True)[mark])


Head = tuple[UUID, int, str]
"""A head of a pull request: its repository, its number and the head SHA (`failed`, `attempts`)."""
Mark = tuple[UUID, int, str, str]
"""A link's look at its readied head (`revert`): the repository, the number, the current head SHA and the head key the
link's state marks readied."""


def _head(repo_id: object, number: int, head_sha: str) -> Head:
    return UUID(str(repo_id)), int(number), str(head_sha)


def _arrays(heads: Sequence[Head]) -> tuple[list[UUID], list[int], list[str]]:
    """The three arrays of `_HEADS`, in one order."""
    return [head[0] for head in heads], [head[1] for head in heads], [head[2] for head in heads]


@dataclass(frozen=True)
class Shown:
    """The reader's row of a pull request as the Ready reads need it (`SHOWN`)."""

    org_id: UUID
    repo_id: UUID
    number: int
    full_name: str
    head_sha: str
    state: str
    draft: bool


def shown_many(connection: Connection, pulls: Sequence[tuple[UUID, int]]) -> dict[tuple[UUID, int], Shown]:
    """The reader's rows of the given pull requests in one statement (`SHOWN`); a pull request of a repository that is
    no longer listed or coordinated, or that the reader does not keep, is absent."""
    wanted = list(dict.fromkeys(pulls))
    rows = connection.execute(SHOWN, ([repo for repo, _ in wanted], [number for _, number in wanted])).fetchall()
    return {
        (UUID(str(row[0])), int(row[1])): Shown(
            UUID(str(row[2])), UUID(str(row[0])), int(row[1]), str(row[3]), str(row[4]), str(row[5]), bool(row[6])
        )
        for row in rows
    }


def _reverts(connection: Connection, marks: Sequence[Mark], now: datetime, *, write: bool) -> dict[Mark, str | None]:
    """`revert` of every given mark, with one statement per kind for all of them (`SHOWN`, `READIED_BEFORE`,
    `REVERT_RECORDED` per organization). Without `write` it records nothing and reads no `SEEN_READY`: a mark whose
    answer needs them is None, and `revert` looks at it on its own (`Looks.revert`)."""
    wanted = list(dict.fromkeys(marks))
    shown = shown_many(connection, [(mark[0], mark[1]) for mark in wanted])
    found: dict[Mark, str | None] = dict.fromkeys(wanted, SETTLED)
    looked = [mark for mark in wanted if (mark[0], mark[1]) in shown and shown[mark[0], mark[1]].state == "open"]
    if not looked:
        return found  # closed or not in the reader's row: nothing to compensate
    heads = list(dict.fromkeys((mark[0], mark[1], mark[2]) for mark in looked))
    params = (*_arrays(heads), now - 2 * pull_store.LIVE_WINDOW, now - CLAIM_WINDOW)
    rows: dict[Head, list[tuple[Any, ...]]] = {}
    for row in connection.execute(READIED_BEFORE, params).fetchall():
        rows.setdefault(_head(row[0], row[1], row[2]), []).append(tuple(row[3:]))
    mine = {
        mark: [
            row for row in rows.get((mark[0], mark[1], mark[2]), []) if hubfacts.head_key(*mark[:2], row[0]) == mark[3]
        ]
        for mark in looked
    }
    compensated = _compensated(connection, shown, mine)
    for mark, readies in mine.items():
        if not readies:
            continue  # no hub Ready of the marked head within the window: settled
        judged, written = _judged(readies, compensated.get(mark, {}), now)
        pull = shown[mark[0], mark[1]]
        answer = _looked(connection, pull, mark[2], judged, compensated.get(mark, {}), now=now, write=write)
        # Readies in flight together are judged together (Review 1 of 07edfac): when a compensation of one of them was
        # written, the group's end is told as `REVERTED`, never `SETTLED` from another one's compensation that then
        # ended `stale` or from a Ready answered with its own head
        found[mark] = REVERTED if answer == SETTLED and written else answer
    return found


def _looked(  # noqa: PLR0911 - one fallback, its answers in their order
    connection: Connection,
    pull: Shown,
    head_sha: str,
    found: Sequence[Any],
    compensated: Mapping[str, Compensated],
    *,
    now: datetime,
    write: bool,
) -> str | None:
    """`revert`'s answer for the one Ready `_judged` names (`revert`'s list, without the group's written flag); None
    without `write` where the answer needs the reader's `SEEN_READY` and perhaps a record (`_reverts`)."""
    from agent_hub.prflow import ready as ready_job  # noqa: PLC0415 - `prflow.ready` imports this module lazily

    head, start, ran, done, ended = str(found[0]), found[1], found[2], bool(found[3]), bool(found[4])
    if start is None:  # recorded, not claimed yet
        return OPEN if now - found[7] <= pull_store.LIVE_WINDOW else SETTLED
    waiting = OPEN if now - ran <= pull_store.LIVE_WINDOW else SETTLED
    if not (done or bool(found[6]) or (not ended and now - start > CLAIM_WINDOW)):
        return SETTLED if ended else waiting
    if pull.head_sha != head_sha:
        return waiting
    # the job records the compensation of a Ready that named the newer head under its clear key, and of one whose
    # answer or outcome did not under its unclear key, both of exactly that Ready (Review 1 of 9514847); this look (no
    # head in hand) finds either and records the latter, so one compensation per Ready (Review 1 of 3879e59)
    key, detail = ready_job.compensation(pull.full_name, pull.number, head, str(found[5]), unclear=True)
    recorded = compensated.get(str(found[5]))
    if recorded is not None:
        if recorded[0]:
            return REVERTED  # written back to draft: told now
        return SETTLED if recorded[1] else waiting  # it ended without the write, or waits for its run
    if ended:
        # the job closed that Ready (`done`, `store.READY_UNCLEAR`) and records in the outcome's transaction
        # the compensation of every answer with another head or none and of every unclear outcome (Review 1 of
        # 3879e59): none under either key proves GitHub answered exactly the readied head - no race (Review 1 of
        # c8ead03)
        return SETTLED
    if pull.draft:
        return waiting
    if not write:
        return None  # a claim the hub stopped after: looked at on its own, with the reader's draft changes
    if seen_ready(connection, pull.repo_id, pull.number, start, ran):
        return SETTLED
    intent = (uuid7(), pull.org_id, pull.repo_id, pull.number, head_sha, REVERT, key, MODE)
    connection.execute(pull_store._RECORD, (*intent, json.dumps(detail, sort_keys=True), now))
    return waiting  # recorded now: told once the job wrote it


Compensated = tuple[bool, bool, datetime | None]
"""The compensation of one Ready (`_compensated`): whether it was written (`done`), whether it has an outcome at all,
and when its outcome was recorded (None without one)."""


def _compensated(
    connection: Connection, shown: Mapping[tuple[UUID, int], Shown], mine: Mapping[Mark, Sequence[Sequence[Any]]]
) -> dict[Mark, dict[str, Compensated]]:
    """The compensation of each Ready of each mark's readied head (`REVERT_RECORDED`, one statement for all their keys
    per organization), by the mark and the Ready's key: whether it was written (`done`), whether it has an outcome at
    all and the newest time of an outcome; a Ready without one is absent."""
    from agent_hub.prflow import ready as ready_job  # noqa: PLC0415 - `prflow.ready` imports this module lazily

    owners: dict[tuple[UUID, str], list[tuple[Mark, str]]] = {}
    for mark, readies in mine.items():
        pull = shown[mark[0], mark[1]]
        for row in readies:
            for unsure in (False, True):
                key, _ = ready_job.compensation(pull.full_name, pull.number, str(row[0]), str(row[5]), unclear=unsure)
                owners.setdefault((pull.org_id, key), []).append((mark, str(row[5])))
    keys: dict[UUID, list[str]] = {}
    for org, key in owners:
        keys.setdefault(org, []).append(key)
    found: dict[Mark, dict[str, Compensated]] = {}
    for org, wanted in keys.items():
        for key, done, ended, at in connection.execute(REVERT_RECORDED, (org, wanted)).fetchall():
            for mark, ready_key in owners[org, str(key)]:
                of_mark = found.setdefault(mark, {})
                before = of_mark.get(ready_key, (False, False, None))
                newest = at if before[2] is None or (at is not None and at > before[2]) else before[2]
                of_mark[ready_key] = (before[0] or bool(done), before[1] or bool(ended), newest)
    return found


def _judged(
    mine: Sequence[Sequence[Any]], compensated: Mapping[str, Compensated], now: datetime
) -> tuple[Sequence[Any], bool]:
    """The Ready of the marked head the fallback judges, and whether a compensation of a Ready overlapping it was
    written (Review 1 of 3a898eb and of 07edfac).

    A Ready is settled once its compensation has an outcome (settled then), or - without a compensation under either
    key - once it ended (`done` answered with its own head, a clear refusal, `stale`: settled at its newest run row),
    or once it was never claimed within `store.LIVE_WINDOW` of its record (expired: settled at the window's end).
    Its lifetime runs from its record to its settlement (open while it is not settled). Readies whose lifetimes
    overlap form one group - a Ready recorded at or before the settlement of the group so far joins it -, and only the
    newest group is judged: a Ready counts as later only when it was recorded after every Ready before it was settled,
    so a Ready asked again after the first one's compensation was written (the head brought back) is judged on its own,
    while two Readies in flight together (auto-merge's and a session's of one head) are judged together.

    Of that group: the first Ready not settled yet as `READIED_BEFORE` ranks them (the look stays `open` until each
    one's own compensation ended), else one whose compensation was written (`reverted`), else the newest by its record.
    The flag is true when any compensation of the group was written: `revert` then answers `reverted` instead of
    `settled`, so a second Ready's compensation that ended `stale` after the first one's was written never hides it."""

    def settlement(row: Sequence[Any]) -> datetime | None:
        compensation = compensated.get(str(row[5]))
        if compensation is not None:
            return compensation[2] if compensation[1] else None
        if row[1] is None and now - row[7] > pull_store.LIVE_WINDOW:
            return cast(datetime, row[7]) + pull_store.LIVE_WINDOW  # never claimed within the window: it expired
        return cast(datetime | None, row[2]) if bool(row[4]) else None

    group: list[Sequence[Any]] = []
    end: datetime | None = None
    for row in sorted(mine, key=lambda row: cast(datetime, row[7])):
        settled_at = settlement(row)
        if group and (end is None or row[7] <= end):
            group.append(row)
            end = None if end is None or settled_at is None else max(end, settled_at)
        else:
            group, end = [row], settled_at
    members = {str(row[5]) for row in group}
    ranked = [row for row in mine if str(row[5]) in members]

    def written(row: Sequence[Any]) -> bool:
        compensation = compensated.get(str(row[5]))
        return compensation is not None and compensation[0]

    any_written = any(written(row) for row in ranked)
    unsettled = [row for row in ranked if settlement(row) is None]
    if unsettled:
        return unsettled[0], any_written
    found = next((row for row in ranked if written(row)), None)
    return (found or max(ranked, key=lambda row: cast(datetime, row[7]))), any_written


def seen_ready(
    connection: Connection, repo_id: UUID, number: int, start: datetime, ran: datetime, *, bounded: bool = True
) -> bool:
    """Someone else's hand took the pull request out of draft (`SEEN_READY`) for a Ready claimed at `start` whose newest
    run row is at `ran`. With `bounded` (the fallback) a change to false later than `CLAIM_WINDOW` after `ran` counts
    as someone else's too; without it (the job's own compensation, Review 1 of 3879e59) only a change back to draft or
    the readied head leaving draft before the newer head do, so a lagging reader never ends the job's compensation."""
    until = ran + CLAIM_WINDOW if bounded else None
    params = {"repo": repo_id, "number": number, "start": start, "until": until}
    seen = connection.execute(SEEN_READY, params).fetchone()
    return seen is not None and bool(seen[0])


def refuses_below_gate_work(version: int | None) -> bool:
    """Check H3e refuses a registration without `ready_target` from a runner of `version` (module docstring): True for
    an unknown version (None) and for one below `policy.GATE_WORK_MINIMUM`, read at the call (ADR-1932, amendment of
    2026-12-22 point 3)."""
    return version is None or version < policy.GATE_WORK_MINIMUM


def writes_for(org: UUID) -> bool:
    """The hub can write Ready for `org` now (module docstring): the organization has an available writer of the
    coordinator role (`prflow.live.WRITER`, `OrgWriters.writer_of`, ADR-1759 section 7: `pull.lifecycle`), from memory
    only. Never the merge executor's `merge` token (E-93)."""
    return live.WRITER[0].writer_of(org) is not None


def decide(  # noqa: PLR0911 - one check, its answers in their order (the refusal of gate work read in place)
    connection: Connection,
    operation_type: str,
    facts: ReadyFacts | None,
    *,
    org: UUID,
    wg_id: UUID,
    task_id: UUID,
    announced: Callable[[], bool] = lambda: False,
    version: Callable[[], int | None] = lambda: None,
    switches: Any = None,
    now: datetime | None = None,
) -> Decision | None:
    """The decision of check H3e (module docstring), None for every other type, for a registration that wants no Ready
    and for one without `ready_target` from a device that did not announce `READY_HUB` (`announced`, read only then)
    whose runner is of version `policy.GATE_WORK_MINIMUM` or later (`version`, read only then; None: unknown).
    `switches` are the hub's features and `now` the hub's time: a pull request outside the core repositories is decided
    only while the hub acts for them (`outside_decision`; None: off)."""
    if operation_type != TYPE or (facts is not None and not facts.wanted):
        return None
    if facts is None or not facts.complete():
        if announced():
            return Decision(code=MISSING)
        if refuses_below_gate_work(version()):
            # its own Ready rule would judge Review 2 with the base's `review2_model`: no gate work for it (ADR-1932)
            return Decision(code=RUNNER_OUTDATED)
        # a runner from version 7 without the feature still decides Ready on the device with the hub's Review 2 model
        return None
    del wg_id  # the pull request is the task's own by the hub's records, under whatever epoch it was linked
    repo, number, head_sha = cast(tuple[str, int, str], (facts.repo, facts.number, facts.head_sha))
    owned = connection.execute(OWN, {"org": org, "repo": repo, "number": number, "task": task_id}).fetchone()
    if owned is None:
        # the hub ties pull requests to tasks only in coordinated repositories (`hub.core_pull_task`): a pull request
        # in a repository the hub does not keep is `not_coordinated`, one in a coordinated repository `not_own`
        coordinated = connection.execute(COORDINATED, (org, repo)).fetchone() is not None
        return (
            Decision(code=CODE, reason="not_own")
            if coordinated
            else outside_decision(connection, facts, org=org, task_id=task_id, switches=switches, now=now)
        )
    pull = pull_store.read_pull(connection, owned[0], number)
    if pull is not None and not _same(pull, org, repo, number):
        # refused before any fact of the pull request is read (the assessor never runs for a target not the task's)
        return Decision(code=CODE, reason="not_own")
    reason = _reason(connection, pull, head_sha, facts.own())
    if reason is not None or pull is None:
        return Decision(code=CODE, reason=reason or "not_coordinated")
    return Decision(pull=pull, head_sha=head_sha, task=task_id, own=facts.own())


def outside_decision(
    connection: Connection, facts: ReadyFacts, *, org: UUID, task_id: UUID, switches: Any, now: datetime | None
) -> Decision:
    """The decision of a pull request in a repository the hub does not coordinate (module docstring): from the row the
    hub keeps outside the core repositories, its review records and the hub's own read of it (`outside_ready`), while
    the hub acts for them; `not_coordinated` as before without such a row, with the switches off or without `now`."""
    repo, number, head_sha = cast(tuple[str, int, str], (facts.repo, facts.number, facts.head_sha))
    scope = github_access.process_scope()
    row = None if now is None else outside_ready.kept(connection, org, repo, number, switches, scope=scope)
    if row is None or now is None:
        return Decision(code=CODE, reason="not_coordinated")
    found = outside_ready.reason(row, head_sha=head_sha, task=task_id, own=facts.own(), now=now)
    # a refusal a newer read may change makes the row due for the reader's next pass (`outside_ready.DUE_NOW`)
    outside_ready.due_now(connection, row, found, now)
    if found is None and not writes_for(org):
        found = "hub_writer_unavailable"
    if found is not None:
        return Decision(code=CODE, reason=found)
    return Decision(head_sha=head_sha, task=task_id, own=facts.own(), outside=row)


def _same(pull: pull_store.Pull, org: UUID, repo: str, number: int) -> bool:
    """The reader's row is exactly the plaintext pull request of the runner, in the task's organization."""
    return pull.org_id == org and pull.full_name.lower() == repo_names.present(repo) and pull.view.number == number


def _reason(connection: Connection, pull: pull_store.Pull | None, head_sha: str, own: int | None) -> str | None:
    """The reason of a refusal of the pull request at `head_sha` (module docstring), None when Ready passes. The
    runner read a draft: a reader's row that names no draft disagrees with it, so nothing is decided on it
    (`facts_unavailable`) - an accepted answer always comes with a recorded intent."""
    if pull is None:
        return "not_coordinated"
    moved = "not_open" if pull.view.state != "open" else "stale_head" if pull.view.head_sha != head_sha else None
    if moved is not None or not pull.view.draft:
        return moved or "facts_unavailable"
    assessment = FactsAssessor().assess(connection, pull)
    found: str | None = "facts_unavailable"
    if assessment is not None and assessment.head_sha == head_sha:
        found = refusal_of(assessment, own)
    return "hub_writer_unavailable" if found is None and not writes_for(pull.org_id) else found


def refusal(decision: Decision | None) -> tuple[str, str] | None:
    """The refusal of H3e as `(state, code)`, None when it passes."""
    return None if decision is None or decision.code is None else ("rejected", decision.code)


def record(connection: Connection, decision: Decision | None, operation: UUID, now: datetime) -> bool:
    """The `ready` intent of an accepted decision (module docstring), once per operation; whether it was recorded now
    (`answer` is sent only then); outside the core repositories the mark of the row (`outside_ready.mark`) instead."""
    if decision is not None and decision.outside is not None and decision.head_sha is not None:
        row, head = decision.outside, decision.head_sha
        return outside_ready.mark(connection, row, head=head, operation=operation, actor=decision.own, now=now)
    if decision is None or decision.pull is None or decision.head_sha is None:
        return False
    pull = decision.pull
    key = plan.intent_key(pull.full_name, pull.view.number, decision.head_sha, KIND, f"operation:{operation}")
    detail: dict[str, Any] = {"origin": "session"}
    if decision.own is not None:
        detail["actor"] = decision.own  # the job's revalidation reads the hold for the same account
    intent = plan.Intent(KIND, key, decision.head_sha, detail)
    if not pull_store.record_new(connection, pull, [intent], now, mode=MODE):
        return False
    if decision.task is not None:
        head = hubfacts.head_key(pull.repo_id, pull.view.number, decision.head_sha)
        values = {"head": head, "repo": pull.repo_id, "number": pull.view.number, "task": decision.task}
        connection.execute(MARK, values)
    return True


def tell(decision: Decision | None, effects: Effects) -> None:
    """A `ready` intent `record` recorded begins after the commit (`ORDERED`, `hubdecide.begin_ready`)."""
    if decision is not None and decision.pull is not None:
        effects.signal(ORDERED, repo_id=decision.pull.repo_id, number=decision.pull.view.number)


def ordered(
    connection: Connection,
    repo_id: UUID,
    number: int,
    head_sha: str,
    *,
    head_key: str,
    now: datetime,
    paced: bool = False,
) -> str:
    """Auto-merge's Ready of a finished draft (`agent_hub.automerge.store`, "Ready"): the hub records its own `ready`
    intent of the mode `hub` for exactly `head_sha` - once per head key -, which its writer carries out
    (`agent_hub.prflow.ready`), and orders no device: `RECORDED`. `NO_WRITER` when the hub cannot write for the
    organization now (`writes_for`): auto-merge then keeps the device's order for a runner that does not announce
    `READY_HUB`. `HELD` when a person's draft hold stands (`refusal_of` without a session's account: bots and apps, the
    merge account's App among them, hold nothing): only a person's Ready ends it, so auto-merge tells the task once
    per head instead of waiting silently. `NOT_NOW` when the reader keeps no open draft at that head, or the hub's facts
    of exactly it refuse Ready otherwise by the same rule as H3e (`refusal_of`: the reviews, an unread hold) or are not
    fresh: nothing recorded, and auto-merge wants it again on its next report. `EXHAUSTED` when `MAX_ATTEMPTS` hub
    Ready intents of the head exist already: nothing recorded, the task was told once (`failed`). Each but `RECORDED`
    names its reason in the hub's log, since the hub's own pass keeps no audit row of it (ADR-3487), and again only when
    the head or the reason changed (`_LOGGED`).

    A link's state marks the one head readied last, so its decision asks `failed` before it wants the next Ready of that
    head (`automerge.store._ready_failed`), and wants a Ready of any other head without asking. A caller without a link
    has no such mark and is `paced` (`_paced`): `NOT_NOW` while the newest hub Ready of the head waits or runs, or waits
    out a failure that passes by itself (`plan.unsent_wait`), and `FINAL` once one was written and the reader recorded
    no change back to draft since. After such a change the next Ready follows, within `MAX_ATTEMPTS` as every other."""

    def dropped(outcome: str, reason: str) -> str:
        if _LOGGED.get((repo_id, number)) != (head_sha, reason):
            if len(_LOGGED) >= LOGGED_MAX:
                _LOGGED.clear()
            _LOGGED[(repo_id, number)] = (head_sha, reason)
            LOG.info("ready not recorded pull=%s#%d head=%s reason=%s", repo_id, number, head_sha, reason)
        return outcome

    pull = pull_store.read_pull(connection, repo_id, number)
    if pull is None or pull.view.state != "open" or pull.view.head_sha != head_sha or not pull.view.draft:
        moved = "stale_head" if pull is not None and pull.view.head_sha != head_sha else "no_draft"
        if pull is None or pull.view.state != "open":
            moved = "not_open"
        return dropped(NOT_NOW, moved)
    if not writes_for(pull.org_id):
        return dropped(NO_WRITER, "hub_writer_unavailable")
    assessment = FactsAssessor().assess(connection, pull)
    if assessment is None or assessment.head_sha != head_sha:
        return dropped(NOT_NOW, "facts_unavailable")
    refused = refusal_of(assessment)
    outcome = HELD if refused == "draft_hold" else NOT_NOW
    if refused is None and paced:
        outcome, refused = _paced(connection, _head(repo_id, number, head_sha), now)
    if refused is not None:
        return dropped(outcome, refused)
    # each Ready of a head that ended without the write is wanted again under a new attempt (`failed`), at most
    # `MAX_ATTEMPTS` per head; one whose failure passes by itself is no attempt, but has its number in the key
    recorded, passed = connection.execute(COUNT, (repo_id, number, head_sha)).fetchone() or (0, 0)
    if recorded - passed >= MAX_ATTEMPTS:
        return dropped(EXHAUSTED, "attempts_exhausted")
    key = plan.intent_key(pull.full_name, number, head_sha, KIND, f"auto_merge:{head_key}:{recorded}")
    intent = plan.Intent(KIND, key, head_sha, {"origin": "auto_merge"})
    pull_store.record_new(connection, pull, [intent], now, mode=MODE)
    return RECORDED


def _paced(connection: Connection, head: Head, now: datetime) -> tuple[str, str | None]:
    """Whether the hub's next Ready of a draft without a link may follow (`ordered`, `paced`), as the outcome and the
    reason that holds it, None when it may: it waits while `failed` finds nothing for the head. Unlike there, a written
    Ready is final only until the reader recorded a change back to draft after it (`DRAFTED_AGAIN`), such as after a
    push of another head; then a newer Ready of the head is judged on its own. Without such a change it is `FINAL` once
    the reader had `CLAIM_WINDOW` to see the draft end (a newer Ready that never ran: `store.LIVE_WINDOW`), before that
    it waits. A draft that ended and came back between two reads leaves no change, so it stays `FINAL`."""
    found = connection.execute(NEWEST, _arrays([head])).fetchone()
    newest = None if found is None else tuple(found[3:])
    if newest is not None and newest[3]:  # a hub Ready of the head was written
        values = {"repo": head[0], "number": head[1], "head": head[2]}
        if connection.execute(DRAFTED_AGAIN, values).fetchone() != (True,):
            over = newest[0] + pull_store.LIVE_WINDOW if newest[2] is None else newest[2] + CLAIM_WINDOW
            return (FINAL, "ready_final") if over <= now else (NOT_NOW, "ready_waits")
        if newest[1] == "done":
            return RECORDED, None
        newest = (*newest[:3], False, newest[4])
    shown = shown_many(connection, [head[:2]]).get(head[:2])
    return (NOT_NOW, "ready_waits") if _failed(newest, shown, head[2], now) is None else (RECORDED, None)


def attempts(connection: Connection, repo_id: UUID, number: int, head_sha: str, *, looks: Looks | None = None) -> int:
    """The hub Ready intents of the head so far that count as an attempt (`MAX_ATTEMPTS`), a session's among them; a
    report's from its `looks`."""
    head = _head(repo_id, number, head_sha)
    return attempts_many(connection, [head])[head] if looks is None else looks.attempts(connection, head)


def attempts_many(connection: Connection, heads: Sequence[Head]) -> dict[Head, int]:
    """`attempts` of every given head in one statement (`COUNTS`)."""
    rows = connection.execute(COUNTS, _arrays(list(dict.fromkeys(heads)))).fetchall()
    return {_head(row[0], row[1], row[2]): int(row[3]) for row in rows}


@dataclass
class Looks:
    """The Ready reads of one report of `POST /v1/device/pr-watch` (ADR-1191, #1939): auto-merge registers the heads
    its links mark readied (`heads` for `failed` and `attempts`, `marks` for `revert`, `automerge.store.prefetch`), and
    the first look of each kind reads them all with one statement per kind (`NEWEST`, `SHOWN`, `COUNTS`,
    `READIED_BEFORE`, `REVERT_RECORDED`) instead of up to four per link. A look the report did not register, or whose
    pull request the report wrote an intent of since (`forget`), is read on its own; `revert`'s record is never made
    ahead of its link's own look. The drafts no link marks readied are `drafts`: the first look at the attempts of one
    reads those of all of them, and the heads whose tries are used up are read by the next `failed` together."""

    heads: list[Head] = field(default_factory=list)
    marks: list[Mark] = field(default_factory=list)
    drafts: list[Head] = field(default_factory=list)
    _failed: dict[Head, str | None] | None = None
    _counts: dict[Head, int] = field(default_factory=dict)
    _reverts: dict[Mark, str | None] | None = None
    _spent: list[Head] = field(default_factory=list)

    def failed(self, connection: Connection, head: Head, now: datetime) -> str | None:
        """`failed` of `head`; the first call reads every registered head, and the attempts of those that failed. One
        that reads the head of a draft reads every one with its tries used up (`_spent`)."""
        if self._failed is None:
            self._failed = failed_many(connection, [*self.heads, *self._spent, head], now)
            ended = [found for found, why in self._failed.items() if why not in (None, ORPHANED)]
            unknown = [found for found in ended if found not in self._counts]
            if unknown:
                self._counts.update(attempts_many(connection, unknown))
        if head not in self._failed:
            left = [found for found in self._spent if found not in self._failed]
            self._failed.update(failed_many(connection, [*left, head], now))
        return self._failed[head]

    def attempts(self, connection: Connection, head: Head) -> int:
        """`attempts` of `head`, read with the report's failed heads (`failed`), with its drafts or on its own."""
        if head not in self._counts:
            left = [draft for draft in self.drafts if draft not in self._counts]
            found = attempts_many(connection, [head, *left])
            self._counts.update(found)
            self._spent.extend(each for each, count in found.items() if count >= MAX_ATTEMPTS)
        return self._counts[head]

    def revert(self, connection: Connection, mark: Mark, now: datetime) -> str:
        """`revert` of `mark`; the first call reads every registered mark without a record (`_reverts`), and a mark
        whose answer needs the reader's look and perhaps a record is looked at on its own, with its record."""
        if self._reverts is None:
            self._reverts = _reverts(connection, [*self.marks, mark], now, write=False)
        found = self._reverts.get(mark)
        if found is None:
            found = cast(str, _reverts(connection, [mark], now, write=True)[mark])
            self.forget(mark[0], mark[1])  # its record changes what a later look of the pull request reads
        return found

    def forget(self, repo_id: UUID, number: int) -> None:
        """Drop what the report read of a pull request once it wrote an intent of it (`automerge.store._readied`,
        `revert`'s record): a later look of it reads again."""
        repo = UUID(str(repo_id))
        for cache in (self._failed, self._counts, self._reverts):
            for key in [key for key in cache or {} if key[0] == repo and key[1] == number]:
                del cast(dict[Any, Any], cache)[key]


def failed_many(connection: Connection, heads: Sequence[Head], now: datetime) -> dict[Head, str | None]:
    """`failed` of every given head with two statements for all of them (`NEWEST`, `SHOWN`)."""
    wanted = list(dict.fromkeys(heads))
    rows = connection.execute(NEWEST, _arrays(wanted)).fetchall()
    newest = {_head(row[0], row[1], row[2]): tuple(row[3:]) for row in rows}
    shown = shown_many(connection, [(head[0], head[1]) for head in wanted])
    return {head: _failed(newest.get(head), shown.get((head[0], head[1])), head[2], now) for head in wanted}


def passes(outcome: str) -> bool:
    """The outcome of a hub Ready that failed for a reason that passes by itself: its write never left the hub, GitHub
    held it with a rate limit, failed itself or gave no answer (`prflow.store.READY_PASSES`)."""
    return re.search(pull_store.READY_PASSES, outcome) is not None


def _failed(row: Sequence[Any] | None, pull: Shown | None, head_sha: str, now: datetime) -> str | None:
    """`failed` of one head from its newest hub Ready (`NEWEST`) and the reader's row (`SHOWN`)."""
    drafted = pull is not None and pull.state == "open" and pull.draft and pull.head_sha == head_sha
    if row is None:
        return ORPHANED if pull is not None and drafted and writes_for(pull.org_id) else None
    recorded_at, outcome, claimed_at, written, passed = row
    if written or outcome == "done":
        return None  # a hub Ready of the head was written: a later one that ended without the write is no failure
    found: str | None
    if outcome is None and claimed_at is None:
        found = EXPIRED if recorded_at <= now - pull_store.LIVE_WINDOW else None
    elif outcome is None:
        found = UNSETTLED if claimed_at <= now - CLAIM_WINDOW else None
    elif passes(outcome) and now < claimed_at + plan.unsent_wait(passed):
        found = None  # the next one waits (`MAX_ATTEMPTS`)
    else:
        found = str(outcome)
    # still waiting, or the reader's row shows no draft at the head any more (written, or moved on): None
    return found if drafted else None


def failed(
    connection: Connection, repo_id: UUID, number: int, head_sha: str, now: datetime, *, looks: Looks | None = None
) -> str | None:
    """Why the Ready of exactly this head that auto-merge marks readied did not happen (Review 2 of #1939), None when it
    still waits, when any hub Ready of the head was written (`done`, also an older one than the newest), or when the
    reader's row no longer shows an open draft at that head (a person marked it ready, or the head moved on) - a Ready
    that happened is never told as failed (Review 1 of #1939):

    - the newest hub Ready's run outcome - `stale` (the pull request or the facts no longer allowed it), `failed` or
      `refused:<code>` -, or `EXPIRED` when it never ran within `store.LIVE_WINDOW`; one whose failure passes by itself
      (`passes`) only once its wait ended (`plan.unsent_wait`);
    - `UNSETTLED` when it was claimed and has no outcome after `CLAIM_WINDOW` (the hub stopped between the claim and the
      write, or the transaction of the outcome failed);
    - `ORPHANED` when there is no hub Ready of the head at all while the reader's row shows the draft at that head and
      the hub can write for the organization now: an older hub's order to a device that no longer writes Ready, or a
      Ready the hub had no writer for (`automerge.store._readied`); auto-merge wants it again only for a reporting
      device that announced `READY_HUB` (`automerge.store._ready_failed`).

    Auto-merge tells the task and wants the Ready again (`agent_hub.automerge.store._ready_failed`). Two statements
    (`NEWEST` on `core_pull_intent_pull`, the reader's row `SHOWN`); a report reads them once for all of its links
    (`looks`, `Looks.failed`)."""
    head = _head(repo_id, number, head_sha)
    if looks is not None:
        return looks.failed(connection, head, now)
    return failed_many(connection, [head], now)[head]


def answer(operation_type: str, facts: ReadyFacts | None) -> dict[str, Any]:
    """The field of an accepted answer of a registration that wanted Ready (`{"ready_target": {"accepted": true}}`),
    empty otherwise."""
    if operation_type != TYPE or facts is None or not facts.wanted:
        return {}
    return {FIELD: {"accepted": True}}


def refused_field(decision: Decision | None) -> dict[str, Any]:
    """The field of a refusal with its reason (`{"ready_target": {"refused": <reason>}}`), empty otherwise."""
    if decision is None or decision.reason is None:
        return {}
    return {FIELD: {"refused": decision.reason}}


def replayed_reason(
    connection: Connection,
    operation_type: str,
    facts: ReadyFacts | None,
    stored: tuple[str, str | None],
    *,
    org: UUID,
    wg_id: UUID,
    task_id: UUID,
    switches: Any = None,
    now: datetime | None = None,
) -> Decision | None:
    """The reason of a repeated registration H3e refused (`rejected` with `CODE` for a registration that wanted
    Ready): the facts as they are now give it; when they would pass now it is `REPLAYED` - a refusal is never turned
    into an acceptance by a repetition. None for every other registration. `switches` and `now` as for `decide`."""
    if operation_type != TYPE or facts is None or not facts.wanted or stored != ("rejected", CODE):
        return None
    found = decide(connection, operation_type, facts, org=org, wg_id=wg_id, task_id=task_id, switches=switches, now=now)
    if found is not None and found.reason is not None:
        return found
    return Decision(code=CODE, reason=REPLAYED)
