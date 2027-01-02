"""The acts of a person on GitHub through their own account (ADR-3726, rule E-102).

What the platform refuses, a person may do as they may on github.com: the central executor writes it with the person's
own connected account, so GitHub judges the right at the write and nobody gains one.

- **Judged** (`judge`): what holds an act now, from the hub's own tables alone. `refusal` is what GitHub would refuse
  too - the wrong state, a conflict, a right the account does not have (`rights`) -, and nothing lifts it. `conditions`
  are the platform's own, and what GitHub's rules hold (`GITHUB_HOLDS`). Who may pass those the hub cannot know, a
  ruleset's bypass list names others than administrators, so they refuse nothing: GitHub judges the write. A right the
  hub does not know refuses.
- **Asked** (`create`, `POST /v1/orgs/{org}/person-acts`): the act with the head pinned, every condition the person
  passes over (`passed_over`) and the request `github.person_act`, sealed to the central executor. A list that leaves a
  present condition out is refused (`conditions_changed`, with the present ones): the person decided on something else.
  The checks count as one (`uncovered`): who passes over an open check passes over the checks, whatever they do next;
  only an assessment that was not read (`checks_unread`) has to be named itself.
  The person's own identity signs the request, or the person's agent with full access signs it (ADR-4749, `_signs`):
  with its own key, or, when it holds the person's identity (an agent from before ADR-082), with that one. The act is
  the same, the row names the agent (`agent_id`), so does every audit row, and the person is told of it at once. An
  agent may also only ask for the act: the person confirms exactly it, and their browser seals and signs the request
  with the confirmation (`stepconfirm.gate.ACT`). Never a session. A release of DFXswiss/agent goes with its approval
  (`release`), never here (`release_approval_required`).
  The same act of the person on the same subject ends the one before it that nothing was written for, whichever
  executor holds it (`_superseded`); one that has its permission stays, since it may have been written, and its
  request stays open for the result (`requests.store.UNWRITTEN`).
- **In every repository** (ADR-3819). For a pull request of a repository the hub does not keep, the facts and the right
  are those the hub read for this person (`outside`), never older than `outside.FRESH` at the write; nothing is written
  on one into `main`, `master` or `staging` unless the repository has no release path and works on that very branch
  (`Pull.released`, ADR-4749), and no merge with a method the repository's settings switch off
  (`METHOD_REFUSED`), which GitHub takes from nobody. A method only a rule of the base excludes is a condition
  (`METHOD_RULED`): who may pass the rule GitHub alone knows. A re-run there passes over `run_unread`: the hub knows
  neither the run nor the right, and GitHub judges both at the write.
- **Written once** (`ask`, `POST /v1/device/requests/{id}/person-act`): the executor names the record it opened, by its
  signature, and the account that record names. Only while GitHub named an account for exactly this record
  (`rights.proven`) anything is written; else the executor has GitHub name it first and asks again (`UNCONFIRMED`).
  Another account than that one, or than the act was ordered for, writes nothing (`ACCOUNT_CHANGED`): the person
  confirmed the act for the account the page named. The record and the account stay locked from there to the end of the
  transaction (`rights`, "Held"), so the right is judged for exactly the proven account; an order (`create`) and the
  approval of a release hold them too (`hold`). An executor from before names no record (`_older`): it writes
  nothing outside the kept repositories, and in a kept one what it could before, by the number the record names.
  The hub judges everything again, the person's membership included, and answers the stored act, which the executor
  compares with the sealed one. A check that moved since the order holds nothing (`uncovered`). `written_at` is set in
  the same transaction, and a request that has one gets no second permission: an answer that was lost is never
  followed by a blind second write.
- **Still permitted** (`stands`, the same route with `permitted`): directly before its write the executor asks once
  more, and the hub answers from its own tables whether the permission stands: the person is still a member, and the
  agent that gave the act still has full access. It gives no second permission.
- **Settled** (`record`): the executor's outcome, a plain code beside its sealed answer. What came of the act on GitHub
  the hub's own reader keeps, which is asked to read the pull request anew.

Each step is one `pr.person_act` audit row, or several where the names of the conditions do not fit into one.
"""

from __future__ import annotations

import re
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, cast
from uuid import UUID

import psycopg

from agent_hub.agents import fullaccess
from agent_hub.agents import proof as agent_proof
from agent_hub.audit.chain import AuditRow, append_audit
from agent_hub.automerge import mergerules, selfmerge
from agent_hub.automerge.hubfacts import GITHUB_MERGE
from agent_hub.crypto.encoding import format_time
from agent_hub.crypto.ids import uuid7
from agent_hub.device.features import PERSON_ACT_AGENT, outdated_devices
from agent_hub.errors import HubError
from agent_hub.merging import requests as merging
from agent_hub.orgs import rights as org_rights
from agent_hub.personacts import outside, rights
from agent_hub.personacts.outcomes import DONE, UNANSWERED
from agent_hub.pulls import review_source
from agent_hub.records import outside_merge
from agent_hub.release import gate, trust
from agent_hub.release import text as release_text
from agent_hub.release.exception import audited
from agent_hub.requests import store
from agent_hub.workflowruns import store as runs
from agent_hub.workflowruns import target

Connection = psycopg.Connection[Any]
AUDIT = "pr.person_act"
KIND = store.PERSON_ACT
PROVES = ("credential.check", KIND)
"""The requests whose executor hands in a proof: the check the person asks for, and the act it writes next."""
MERGE, READY, APPROVE, CLOSE, REOPEN, RERUN, DISPATCH = (
    "merge",
    "ready",
    "approve",
    "close",
    "reopen",
    "rerun",
    "dispatch",
)
ROLLOUT = "rollout"
"""The approval of a release that was merged on GitHub (`release`): nothing is written there."""
PULL_ACTS = (MERGE, READY, APPROVE, CLOSE, REOPEN)
NEEDS = {
    MERGE: "write",
    READY: "write",
    APPROVE: "read",
    CLOSE: "triage",
    REOPEN: "triage",
    RERUN: "write",
    DISPATCH: "write",
}
"""The role GitHub asks for each act."""
OF_THE_AUTHOR = frozenset({READY, CLOSE, REOPEN})
"""What GitHub lets the author of a pull request do without that role."""
GITHUB_HOLDS = {"blocked": "github_blocked", "behind": "github_behind"}
"""GitHub's words for a head one of its own rules holds."""
ANSWER_WITHIN = timedelta(minutes=16)
"""How long after its creation an act without an outcome may still get one: the 15 minutes of a device request."""
SHOWN = 10
SHOWN_FACTS = ("state", "draft", "base", "head", "head_sha", "node_id")
"""What the page says of the pull request itself, the first columns of `_PAGE`."""
RUN_UNREAD = "run_unread"
"""The condition of a re-run in a repository the hub does not keep."""
METHOD_REFUSED = "method_not_allowed"
"""The refusal of a merge with a method the repository's settings switch off."""
METHOD_RULED = "method_ruled"
"""The condition of a merge with a method the repository allows and a rule of the base excludes."""
READ_AWAITED = "read_awaited"
"""The executor asks again: the hub reads the pull request anew before it judges the write (`outside.awaits`)."""
RIGHTS_LOST = "rights_lost"
"""The person left the organization, or lost the workgroup of a release, after the order; or the agent that signed it
lost its full access."""
NOT_PERMITTED = "not_permitted"
"""The answer to an executor that asks whether its permission still stands for a request that holds none (`stands`)."""
ACCOUNT_CHANGED = "account_changed"
"""Another GitHub account than the one the person confirmed the act for."""
OF_CHECKS = re.compile(r"checks(?:_[a-z_]+)?|release_gate|(?:failed|missing|running|skipped|passed): .*", re.DOTALL)
"""The conditions the checks of the head make: their summaries, the gate over them, and each check with its state."""
SLOTS = uuid.UUID("5f0b3c1e-3726-5a00-8000-000000003726")
"""The name space of `Asked.slot`."""
UNREAD = "checks_unread"
"""The whole assessment of the head was not read, its reviews and migrations included."""
_COLUMNS = (
    "id, request_id, org_id, person_id, account_id, act, repo, number, base, head_sha, method, node_id, run_id,"
    " workflow, branch, failed_only, passed_over, role, role_read_at, release_id, created_at, agent_id, written_at,"
    " outcome, outcome_at, passed_over_total"
)
"""The columns of an act; the first 22 are the ones an order writes."""
_FIELDS = tuple(name.strip() for name in _COLUMNS.split(","))


def _pull(records: bool, *, page: bool = False) -> str:
    """The pull request as the hub keeps it, its author, GitHub's word on its merge and the platform's conditions; with
    `page` those of a list of IDs, each after its ID and its repository."""
    one = " AND p.number = %(number)s"
    which = "p.id = ANY(%(ids)s)" if page else "r.org_id = %(org)s AND r.full_name = %(repo)s"
    return (
        f"SELECT {'p.id, r.full_name, ' if page else ''}p.state, p.draft, p.base, p.head, p.head_sha, p.node_id,"
        " p.mergeable_current AND p.mergeable = 'conflict', g.author_id,"
        " CASE WHEN f.head_sha = p.head_sha THEN f.facts -> %(word)s END,"
        " CASE WHEN d.head_sha = p.head_sha THEN d.blockers END, COALESCE(z.frozen, false), "
        + merging.off_at("o", "p.repo_id", "p.number")
        + f", {review_source.held(1, records)} AND p.review1_result = 'no_defect',"
        f" {review_source.held(2, records)} AND p.review2_result = 'no_defect',"
        f" {mergerules.FACT} IS NOT NULL"
        f" AND ({review_source.held(2, records)} AND p.review2_result = 'defects') IS NOT TRUE"
        f" FROM hub.core_repo r JOIN hub.core_pull p ON p.repo_id = r.id{'' if page else one}"
        " LEFT JOIN hub.gh_pull g ON g.repository_id = r.github_id AND g.number = p.number"
        " AND g.owner = split_part(r.full_name, '/', 1)"
        " LEFT JOIN hub.core_pull_facts f ON f.repo_id = p.repo_id AND f.number = p.number"
        " LEFT JOIN hub.core_pull_decision d ON d.repo_id = p.repo_id AND d.number = p.number"
        " LEFT JOIN hub.merge_freeze z ON z.org_id = r.org_id"
        f" WHERE {which} AND r.unlisted_at IS NULL AND r.coordinated"
    )


PULL = {records: _pull(records) for records in (False, True)}
"""One pull request, each table by its unique key."""
PULLS = {records: _pull(records, page=True) for records in (False, True)}
"""The pull requests of one page of the job `personacts.offers`."""
_PAGE = (
    "SELECT p.state, p.draft, p.base, p.head, p.head_sha, p.node_id, a.author_id, a.acts"
    " FROM hub.core_repo r JOIN hub.core_pull p ON p.repo_id = r.id AND p.number = %(number)s"
    " LEFT JOIN hub.core_pull_acts a ON a.pull_id = p.id AND a.head_sha = p.head_sha"
    " WHERE r.org_id = %(org)s AND r.full_name = %(repo)s AND r.unlisted_at IS NULL AND r.coordinated"
)
"""The pull request as its page shows it, with the offers `personacts.offers` stored for its present head."""
_INSERT = (
    f"INSERT INTO hub.person_act ({', '.join(_FIELDS[:22])}) VALUES ({', '.join(['%s'] * 22)}) RETURNING {_COLUMNS}"
)
_NEWEST = (
    f"SELECT {_COLUMNS}, state FROM hub.person_act WHERE org_id = %s AND repo = %s AND number = %s"
    " ORDER BY created_at DESC, id DESC LIMIT %s"
)
_ONE = f"SELECT {_COLUMNS}, state FROM hub.person_act WHERE id = %s AND org_id = %s AND person_id = %s"
_TARGET = "SELECT wg_id FROM hub.deploy_target WHERE id = %s AND org_id = %s AND retired_at IS NULL"
_FORK = (
    "SELECT 1 FROM hub.core_repo r JOIN hub.core_pull_facts f ON f.repo_id = r.id AND f.number = %s"
    " WHERE r.org_id = %s AND r.full_name = %s AND f.facts ->> 'fork' = 'true'"
)
"""Whether the kept facts call the pull request a fork's, which is no release (`release.review_page`, "No fork")."""
_OPEN = (
    "SELECT 1 FROM hub.device_request WHERE user_id = %s AND created_at > %s AND kind = ANY(%s)"
    " AND state IN ('pending', 'delivered') ORDER BY created_at, id FOR UPDATE"
)
"""The person's open requests whose executor may prove their account or ask for a write (index
`device_request_user`)."""
_BEFORE = (
    "SELECT id, request_id FROM hub.person_act WHERE person_id = %s AND act = %s AND repo = %s AND release_id IS NULL"
    " AND outcome IS NULL AND number IS NOT DISTINCT FROM %s AND run_id IS NOT DISTINCT FROM %s"
    " AND workflow IS NOT DISTINCT FROM %s AND branch IS NOT DISTINCT FROM %s ORDER BY created_at, id"
)
_REPLACED = (
    "UPDATE hub.person_act SET outcome = 'act_stale', outcome_at = %s, state = 'failed' WHERE id = %s"
    f" AND written_at IS NULL AND outcome IS NULL RETURNING {_COLUMNS}"
)
_ASKED = f"SELECT {_COLUMNS} FROM hub.person_act WHERE request_id = %s FOR UPDATE"
_WRITTEN = "UPDATE hub.person_act SET written_at = %s, account_id = %s, role = %s, role_read_at = %s WHERE id = %s"
_RECORD = (
    "UPDATE hub.person_act SET outcome = %s, outcome_at = %s, state = %s WHERE request_id = %s AND outcome IS NULL"
    f" RETURNING {_COLUMNS}"
)
_FINISH = (
    f"UPDATE hub.person_act SET outcome = %s, outcome_at = %s, state = '{DONE}' WHERE id = %s RETURNING {_COLUMNS}"
)
_UNANSWERED = (
    f"UPDATE hub.person_act SET outcome = '{UNANSWERED}', outcome_at = created_at + %s, state = 'failed'"
    " WHERE id IN (SELECT id FROM hub.person_act WHERE state = 'waiting' AND outcome IS NULL AND created_at < %s"
    f" ORDER BY created_at LIMIT %s FOR UPDATE SKIP LOCKED) RETURNING {_COLUMNS}"
)
_STATE = (
    f"UPDATE hub.person_act SET state = CASE WHEN outcome = '{DONE}' THEN 'done' ELSE 'failed' END"
    " WHERE state = 'waiting' AND outcome IS NOT NULL"
)
"""The state of the acts the previous hub code ended, which writes the outcome alone."""
_MOVED = (
    "UPDATE hub.core_pull p SET changed_at = %(at)s FROM hub.core_repo r WHERE r.org_id = %(org)s"
    " AND r.full_name = %(repo)s AND r.unlisted_at IS NULL AND r.coordinated AND p.repo_id = r.id"
    " AND p.number = %(number)s AND (p.changed_at IS NULL OR p.changed_at < %(at)s)"
)


@dataclass(frozen=True)
class Asked:
    """What a person asks for (`models.PersonActBody`); a pull request act pins `base` and `head_sha`."""

    act: str
    repo: str
    number: int | None = None
    base: str | None = None
    head_sha: str | None = None
    method: str | None = None
    run_id: int | None = None
    workflow: str | None = None
    branch: str | None = None
    failed_only: bool | None = None
    """A re-run of the failed jobs alone; every other act and a re-run of the whole run name none."""

    def sealed(self) -> dict[str, Any]:
        """The act as the sealed body of the request names it; `failed_only` only when it is true, so an executor that
        does not know it reads every other act as before and refuses this one."""
        only = {"failed_only": True} if self.failed_only else {}
        return only | {
            "act": self.act,
            "repo": self.repo,
            "number": self.number,
            "base": self.base,
            "head_sha": self.head_sha,
            "method": self.method,
            "run_id": self.run_id,
            "workflow": self.workflow,
            "branch": self.branch,
        }

    def slot(self) -> UUID:
        """The slot of its device request, one per act and what it acts on: two different acts run side by side, the
        same one again replaces the open one nothing was written for (`requests.store.UNWRITTEN`)."""
        named = (self.act, self.repo, self.number, self.run_id, self.workflow, self.branch)
        return uuid.uuid5(SLOTS, "\n".join("" if value is None else str(value) for value in named))


@dataclass(frozen=True)
class Judged:
    """What holds an act now (module docstring)."""

    refusal: str | None = None
    conditions: tuple[str, ...] = ()
    needs: str = "write"


@dataclass(frozen=True)
class Pull:
    """A row of `PULL`."""

    state: str
    draft: bool
    base: str
    head: str
    head_sha: str
    node_id: str | None
    conflict: bool
    author: int | None
    word: Any
    blockers: list[str] | None
    frozen: bool
    off: bool
    review1: bool | None
    review2: bool | None
    follows: bool = False
    """Review 2 follows the merge of the pull request (`mergerules.FACT`) and none of its head has defects."""
    kept: bool = True
    """False for a pull request of a repository the hub does not keep (`outside`)."""
    methods: list[str] | None = None
    """The merge methods the repository allows, None while they are not known and for a kept pull request."""
    ruled: list[str] | None = None
    """Those of them a rule of the base excludes."""
    working_base: str | None = None
    """The branch a repository without a release path works on (`outside.working_base`), None for a kept pull request
    and wherever the base's name alone decides."""

    def released(self) -> bool:
        """The base is a release base the platform writes nothing into: a name of `outside_merge.released` in a
        repository the hub does not keep, unless the repository works on exactly this branch."""
        return not self.kept and outside_merge.released(self.base) and self.base != self.working_base

    def holds(self) -> str | None:
        """The rule of GitHub that holds the merge, as far as the hub keeps GitHub's word."""
        return GITHUB_HOLDS.get(str(self.word.get("state"))) if isinstance(self.word, dict) else None


@dataclass(frozen=True)
class Scope:
    """Who asks, where and when: the person, the organization, the switches of the workflow runs and the time."""

    person: UUID
    org: UUID
    now: datetime
    switches: runs.Switches = field(default_factory=lambda: runs.Switches(records=False, mirror=False))


def pull(connection: Connection, scope: Scope, repo: str, number: int) -> Pull | None:
    """The pull request as the hub keeps it, None for one it does not keep."""
    params = {"org": scope.org, "repo": repo, "number": number, "word": GITHUB_MERGE}
    row = connection.execute(PULL[scope.switches.records], params).fetchone()
    if row is not None:
        return Pull(*row)
    named = outside.of(connection, scope.person, scope.org, repo, number)
    return None if named is None or not named.read else _outside(named)


def _outside(named: outside.Named) -> Pull:
    """The facts of `outside` in the form of a kept pull request: no condition of the platform but the freeze."""
    found = cast(Any, named)
    return Pull(
        state=found.state,
        draft=found.draft,
        base=found.base,
        head=found.head,
        head_sha=found.head_sha,
        node_id=found.node_id,
        conflict=found.conflict,
        author=found.author_id,
        word={"state": found.word},
        blockers=[] if found.word in outside.RULES_READ else [outside.UNREAD_RULES],
        frozen=found.frozen,
        off=False,
        review1=None,
        review2=None,
        kept=False,
        methods=found.methods,
        ruled=found.ruled,
        working_base=found.working_base,
    )


def right_of(connection: Connection, scope: Scope, repo: str, number: int | None) -> rights.Right:
    """The right of the person's account in `repo`: the one the job `personacts.rights` read, or for a pull request of a
    repository the hub does not keep the one read with it."""
    found = rights.of(connection, scope.person, scope.org, repo, scope.now)
    named = None if number is None else outside.of(connection, scope.person, scope.org, repo, number)
    return found if named is None else outside.right(named, found, scope.now)


def _merge(found: Pull) -> Judged:
    if found.conflict:
        return Judged("not_mergeable")
    if found.draft and found.node_id is None:
        return Judged("facts_missing")
    held = found.holds()
    codes = [UNREAD] if found.blockers is None else list(found.blockers)
    named = (("draft", found.draft), ("frozen", found.frozen), ("opt_out", found.off), (str(held), held is not None))
    conditions = dict.fromkeys([*(code for code, applies in named if applies), *codes])
    return Judged(None, tuple(conditions), NEEDS[MERGE])


def _ready(found: Pull) -> Judged:
    if not found.draft:
        return Judged("not_draft")
    if found.node_id is None:
        return Judged("facts_missing")
    if not found.kept:
        return Judged(needs=NEEDS[READY])
    second = found.review2 or (found.follows and selfmerge.on())
    missing = (("review1_missing", found.review1), ("review2_missing", second))
    return Judged(None, tuple(code for code, held in missing if not held), NEEDS[READY])


def of_pull(found: Pull | None, act: str) -> Judged:
    """What holds `act` on the pull request, without the person's right."""
    if found is None:
        return Judged("pull_unknown", needs=NEEDS[act])
    wanted = "closed" if act == REOPEN else "open"
    if found.state != wanted:
        return Judged("not_closed" if act == REOPEN else "not_open", needs=NEEDS[act])
    if found.released():
        return Judged(outside.RELEASE_BASE, needs=NEEDS[act])
    if act == MERGE:
        return _merge(found)
    if act == READY:
        return _ready(found)
    return Judged(needs=NEEDS[act])


def _refused(right: rights.Right, judged: Judged, act: str, author: int | None) -> str | None:
    """Why this person may not act: GitHub's refusal of the state, else the right the account does not have."""
    if judged.refusal is not None:
        return judged.refusal
    own = author is not None and author == right.account
    if act == APPROVE and own:
        return "own_pull"
    # also the author's own account is judged only while the hub has read its right
    return None if own and act in OF_THE_AUTHOR and right.role is not None else right.refusal(judged.needs)


def _of_run(connection: Connection, scope: Scope, asked: Asked) -> Judged:
    """What holds a start or a re-run: the platform's first refusal of the same request (`workflowruns.store.judge`) is
    the condition the person passes over; a run that is unknown or not completed, and one without a failed job when only
    those are asked for, GitHub refuses itself."""
    found = target.repository(connection, scope.org, asked.repo)
    try:
        with connection.transaction():
            runs.judge(
                connection,
                scope.person,
                scope.org,
                found,
                action=RERUN if asked.act == RERUN else "start",
                workflow=asked.workflow,
                branch=asked.branch,
                run_id=asked.run_id,
                failed_only=asked.failed_only is True,
                switches=scope.switches,
                now=scope.now,
            )
    except target.Refused as refused:
        gone = asked.act == RERUN and refused.reason in ("run_unknown", "run_active", "nothing_failed")
        return Judged(refused.reason) if gone else Judged(None, (refused.reason,))
    except HubError as refused:
        return Judged(None, (str((refused.detail or {}).get("reason", refused.code)),))
    return Judged()


def judge(connection: Connection, scope: Scope, asked: Asked, right: rights.Right) -> tuple[Judged, Pull | None]:
    """What holds the act now, its refusal including the person's right, and the pull request of it."""
    if asked.act == RERUN and not outside.keeps(connection, scope.org, asked.repo):
        return Judged(rights.UNNAMED if right.account is None else None, (RUN_UNREAD,), NEEDS[RERUN]), None
    if asked.act not in PULL_ACTS:
        judged = _of_run(connection, scope, asked)
        return Judged(_refused(right, judged, asked.act, None), judged.conditions, judged.needs), None
    found = pull(connection, scope, asked.repo, cast(int, asked.number))
    if found is None and right.reason in rights.UNPROVEN:
        return Judged(right.reason, needs=NEEDS[asked.act]), None
    judged = of_pull(found, asked.act)
    refusal = _refused(right, judged, asked.act, None if found is None else found.author)
    if refusal is None and found is not None:
        moved = (
            ("base_mismatch", found.base != asked.base),
            ("stale_head", found.head_sha != asked.head_sha),
            (METHOD_REFUSED, asked.act == MERGE and found.methods is not None and asked.method not in found.methods),
        )
        refusal = next((reason for reason, applies in moved if applies), None)
    ruled = found is not None and asked.act == MERGE and asked.method in (found.ruled or ())
    return Judged(refusal, (*judged.conditions, *((METHOD_RULED,) if ruled else ())), judged.needs), found


def uncovered(present: Sequence[str], given: Sequence[str], *, ordered: bool = False) -> bool:
    """A present condition the person did not name. The checks move by themselves while one decides, so an open check
    the person named covers every check in every state. `UNREAD` stands for more than checks, so it is named itself.
    Once the act is `ordered`, neither holds it any more: GitHub merges a pinned head at once, and what its own rules
    require it judges itself at the write."""
    checks = ordered or any(OF_CHECKS.fullmatch(code) for code in given)
    return any(
        code not in given and not (checks and OF_CHECKS.fullmatch(code) and (ordered or code != UNREAD))
        for code in present
    )


def audit(connection: Connection, row: tuple[Any, ...], event: str, now: datetime) -> None:
    """The `pr.person_act` rows of one step (module docstring): the person, the act, the pull request, what was passed
    over and the right; no repository or branch name, which the act's own record holds. An act the person's agent signed
    names that agent with every step and says so (`proof.DETAIL`), also one that ends after the agent's request."""
    act = dict(zip(_FIELDS, row, strict=True))
    agent = act["agent_id"]
    proof: Mapping[str, str] = {} if agent is None else agent_proof.DETAIL
    texts = audited(act["passed_over"]) or ["[]"]
    shown = texts if event == "ordered" else texts[:1]
    for part, conditions in enumerate(shown, start=1):
        append_audit(
            connection,
            AuditRow(
                at=now,
                actor_kind="user",
                actor_id=act["person_id"],
                action=AUDIT,
                result="ok" if act["outcome"] in (None, DONE) else "failed",
                org_id=act["org_id"],
                target_kind="person_act",
                target_id=str(act["id"]),
                detail={
                    "event": event,
                    "act": act["act"],
                    "pull": act["number"],
                    "head": act["head_sha"],
                    "count": len(act["passed_over"]),
                    "passed_over": conditions,
                    "part": part,
                    "parts": len(shown),
                    "role": act["role"],
                    "role_read_at": None if act["role_read_at"] is None else format_time(act["role_read_at"]),
                    "outcome": act["outcome"],
                    **proof,
                },
                agent_id=agent,
            ),
        )


def insert(
    connection: Connection,
    scope: Scope,
    asked: Asked,
    right: rights.Right,
    passed_over: Sequence[str],
    *,
    request: UUID | None,
    node_id: str | None = None,
    release: UUID | None = None,
    agent: UUID | None = None,
) -> tuple[Any, ...]:
    """Store the judged act, with the person's `agent` that signed it; the caller audits it (`audit`), after every row
    lock it still takes."""
    values = (
        UUID(uuid7(int(scope.now.timestamp() * 1000))),
        request,
        scope.org,
        scope.person,
        right.account,
        asked.act,
        asked.repo,
        asked.number,
        asked.base,
        asked.head_sha,
        asked.method,
        node_id,
        asked.run_id,
        asked.workflow,
        asked.branch,
        asked.failed_only or None,
        list(dict.fromkeys(passed_over)),
        right.role,
        right.read_at,
        release,
        scope.now,
        agent,
    )
    return cast(tuple[Any, ...], connection.execute(_INSERT, values).fetchone())


def same_account(right: rights.Right, account: int | None) -> None:
    """Refuse an act the page offered for another `account` than the person's present one."""
    if account is not None and account != right.account:
        raise HubError("conflict", detail={"reason": ACCOUNT_CHANGED})


def hold(connection: Connection, person: UUID, now: datetime) -> None:
    """Keep the person's record and account as they are until the transaction ends, before an order is judged by them.
    First the person's row and their open requests, one of which the order may replace: an executor that holds such a
    request may wait for the account (`rights`, "Held")."""
    store.lock_user(connection, person)
    connection.execute(_OPEN, (person, now - ANSWER_WITHIN, list(PROVES)))
    rights.hold(connection, person)


def _superseded(connection: Connection, scope: Scope, asked: Asked) -> list[tuple[Any, ...]]:
    """End the acts `asked` takes the place of (module docstring), on every executor; their rows for the audit, which
    the caller writes after its own locks. Each request is locked before its act, as `ask` locks them."""
    store.lock_user(connection, scope.person)
    subject = (scope.person, asked.act, asked.repo, asked.number, asked.run_id, asked.workflow, asked.branch)
    ended = []
    for act, request in connection.execute(_BEFORE, subject).fetchall():
        connection.execute("SELECT 1 FROM hub.device_request WHERE id = %s FOR UPDATE", (request,))
        row = connection.execute(_REPLACED, (scope.now, act)).fetchone()
        if row is not None:
            ended.append(row)
    return ended


@dataclass(frozen=True)
class Signer:
    """The person's agent that signed the request of an act itself."""

    agent: UUID
    own_key: bool
    """Signed with the agent's own key; False for an agent that holds the person's identity and signs with that one."""


def _signs(connection: Connection, scope: Scope, signer: Signer, device: UUID, account: int | None) -> None:
    """Whether the person's agent may sign this act itself (ADR-4749, group C). It names the account that writes, as the
    page names it to the person; the executor knows a request an agent's own key signed (`PERSON_ACT_AGENT`; the
    person's signature every executor knows); and the agent has full access at this moment (`agents.fullaccess`).
    Nothing of the person is asked for: no open browser, no sign-in, no passkey. The request's row is locked before the
    agent's (its **Locks**), and a refusal undoes the order."""
    if account is None:
        raise HubError("request_invalid", detail={"pointers": ["/account_id"]})
    outdated = outdated_devices(connection, [str(device)], PERSON_ACT_AGENT) if signer.own_key else None
    if outdated:
        raise HubError("peer_outdated", detail={"devices": outdated})
    fullaccess.still_full(connection, signer.agent, scope.person)


def create(
    connection: Connection,
    scope: Scope,
    asked: Asked,
    passed_over: Sequence[str],
    envelope: dict[str, Any],
    *,
    root_key: bytes,
    signed: str | None = None,
    account: int | None = None,
    signer: Signer | None = None,
) -> tuple[dict[str, Any], store.RequestRow]:
    """`POST /v1/orgs/{org}/person-acts` (module docstring): the stored act and its device request. `signed` is the node
    ID an agent asked its person to sign; it must be the pull request's own. `signer` is the person's agent that signed
    the envelope itself, None for the person: after everything that holds the person too, `_signs` decides on it."""
    org_rights.require(connection, scope.person, org_rights.ORG_MEMBER, org_id=scope.org)
    if asked.act == MERGE and release_text.governs(asked.repo, str(asked.base)):
        raise HubError("forbidden", detail={"reason": "release_approval_required"})
    hold(connection, scope.person, scope.now)
    right = right_of(connection, scope, asked.repo, asked.number)
    same_account(right, account)
    judged, found = judge(connection, scope, asked, right)
    if judged.refusal == METHOD_REFUSED and found is not None:
        raise HubError("conflict", detail={"reason": METHOD_REFUSED, "allowed_methods": found.methods})
    if judged.refusal is not None:
        raise HubError("conflict", detail={"reason": judged.refusal})
    if signed is not None and (found is None or signed != found.node_id):
        raise HubError("conflict", detail={"reason": "node_mismatch"})
    if uncovered(judged.conditions, passed_over):
        raise HubError("conflict", detail={"reason": "conditions_changed", "open_conditions": list(judged.conditions)})
    before = _superseded(connection, scope, asked)
    created = store.create_request(
        connection,
        scope.person,
        envelope,
        scope.now,
        sender=signer.agent if signer is not None and signer.own_key else None,
        slot=asked.slot(),
        root_key=root_key,
        kinds=store.PERSON_ACT_ONLY,
    )
    if created.replayed or created.row.follows:
        raise HubError("id_conflict")
    if signer is not None:
        _signs(connection, scope, signer, created.row.device_id, account)
    node = None if found is None else found.node_id
    agent = None if signer is None else signer.agent
    row = insert(connection, scope, asked, right, judged.conditions, request=created.row.id, node_id=node, agent=agent)
    for old in before:
        actor = store.Actor("user", scope.person)
        replaced = dict(zip(_FIELDS, old, strict=True))["request_id"]
        store.end_chain(connection, replaced, store.FAILED, now=scope.now, actor=actor)
        audit(connection, old, "ended", scope.now)
    audit(connection, row, "ordered", scope.now)
    return view((*row, "waiting")), created.row


def view(row: tuple[Any, ...], conditions: int | None = None) -> dict[str, Any]:
    """The answer form of one stored act (`api/objects.json#/$defs/person_act`), its state after its columns. With
    `conditions` it holds only so many of the conditions passed over, and says how many the row holds
    (`passed_over_total`, kept by a trigger: KONZEPT E-101, migration `20261229050500_condition_totals`)."""
    act = dict(zip((*_FIELDS, "state"), row, strict=True))
    return {
        "id": str(act["id"]),
        "act": act["act"],
        "person_id": str(act["person_id"]),
        "head_sha": act["head_sha"],
        "passed_over": list(act["passed_over"][:conditions]),
        **({} if conditions is None else {"passed_over_total": act["passed_over_total"]}),
        "role": act["role"],
        "created_at": format_time(act["created_at"]),
        "state": act["state"],
        "outcome": act["outcome"],
        "outcome_at": None if act["outcome_at"] is None else format_time(act["outcome_at"]),
    }


def shown_right(right: rights.Right) -> dict[str, Any]:
    """The person's right as the page shows it."""
    return {
        "account_id": right.account,
        "role": right.role,
        "read_at": None if right.read_at is None else format_time(right.read_at),
        "reason": right.reason,
    }


def release_wg(connection: Connection, scope: Scope) -> UUID | None:
    """The workgroup a release of DFXswiss/agent is approved in, where the person may write in it: the one of the bound
    production target (`gate.bound_target`), so its page finds the approval without a merge grant or a linked task."""
    bound = trust.current()
    row = None if bound is None else connection.execute(_TARGET, (bound.target, scope.org)).fetchone()
    if row is None or gate.bound_target(connection, row[0]) is None:
        return None
    return cast(UUID, row[0]) if org_rights.can(connection, scope.person, org_rights.WG_WRITE, wg_id=row[0]) else None


def offered(found: Pull, right: rights.Right) -> list[dict[str, Any]]:
    """Each act on the pull request with what refuses it for this right, and what holds it."""
    acts = []
    for act in PULL_ACTS:
        judged = of_pull(found, act)
        refusal = _refused(right, judged, act, found.author)
        acts.append({"act": act, "refusal": refusal, "conditions": list(judged.conditions)})
    return acts


def offered_outside(named: outside.Named, now: datetime) -> list[dict[str, Any]]:
    """The same for a pull request the hub just read for a person's proven account: what the job `personacts.pulls`
    stores and the page shows."""
    return offered(_outside(named), outside.right(named, rights.Right(named.account_id, True), now))


def pulls(connection: Connection, ids: Sequence[UUID], *, records: bool) -> list[tuple[UUID, str, Pull]]:
    """The pull requests of `ids` in listed repositories, each with its ID and repository."""
    rows = connection.execute(PULLS[records], {"ids": list(ids), "word": GITHUB_MERGE}).fetchall()
    return [(row[0], str(row[1]), Pull(*row[2:])) for row in rows]


def offers(found: Pull, repo: str) -> list[dict[str, Any]]:
    """What holds each act on the pull request, for every kind of person (`rights.KINDS`, `AUTHOR` for the author's own
    account): the stored answer the page selects from. A merge of a governed release is offered with its approval."""
    governed = release_text.governs(repo, found.base)
    offered = []
    for act in PULL_ACTS:
        judged = of_pull(found, act)
        refusals: dict[str, str | None] = {}
        for right in rights.KINDS:
            refusals[right.kind] = _refused(right, judged, act, None)
            refusals[right.kind + rights.AUTHOR] = _refused(right, judged, act, right.account)
        if act == MERGE and governed:
            refusals = dict.fromkeys(refusals, "release_approval_required")
        offered.append({"act": act, "conditions": list(judged.conditions), "refusals": refusals})
    return offered


def _kept_page(connection: Connection, scope: Scope, repo: str, number: int, right: rights.Right) -> dict[str, Any]:
    """The facts of a kept pull request and its acts for the kind of `right`, as `personacts.offers` stored them."""
    row = connection.execute(_PAGE, {"org": scope.org, "repo": repo, "number": number}).fetchone()
    if row is None:
        raise HubError("not_found")
    *facts, author, stored = row
    kind = right.kind + (rights.AUTHOR if author is not None and author == right.account else "")
    unread: list[dict[str, Any]] = [
        {"act": act, "conditions": [], "refusals": {kind: "facts_missing"}} for act in PULL_ACTS
    ]
    acts = [
        {"act": item["act"], "refusal": item["refusals"][kind], "conditions": item["conditions"]}
        for item in stored or unread
    ]
    return {**dict(zip(SHOWN_FACTS, facts, strict=True)), "acts": acts}


def _outside_page(named: outside.Named, repo: str) -> dict[str, Any]:
    """The same for a pull request of a repository the hub does not keep, as `personacts.pulls` stored it; while it is
    not read, nothing is named and no act is offered."""
    if not named.read:
        return {**dict.fromkeys(SHOWN_FACTS), "acts": []}
    acts = named.acts or []
    if release_text.governs(repo, str(named.base)):
        acts = [act | {"refusal": "release_approval_required"} if act["act"] == MERGE else act for act in acts]
    return {**{name: getattr(named, name) for name in SHOWN_FACTS}, "acts": acts}


def of_page(
    connection: Connection, scope: Scope, repo: str, number: int, conditions: int | None = None
) -> dict[str, Any]:
    """`GET /v1/orgs/{org}/person-acts?repo=&number=` (`org:member`): the person's right, each act on the pull request
    with what holds it, and the newest acts, all as the jobs stored them (`offers`, KONZEPT E-101); every act is refused
    `facts_missing` until the first answer of the pull request is stored. A merge of a governed release is offered with
    its approval instead, in the workgroup `release_wg`, which only the release itself names (`release.text.opens`): any
    other branch into `main`, also a fork's `staging`, has no approval. For a repository the hub does not keep,
    `outside` says what came of the read this person asked for. With `conditions` each of the newest acts holds only so
    many of those it passed over (`view`); what an offered act passes over stays whole, since the person confirms
    exactly that list."""
    org_rights.require(connection, scope.person, org_rights.ORG_MEMBER, org_id=scope.org)
    right = rights.shown(connection, scope.person, scope.org, repo)
    named = outside.of(connection, scope.person, scope.org, repo, number)
    if named is None:
        page = _kept_page(connection, scope, repo, number, right)
    else:
        right, page = outside.shown_right(named, right), _outside_page(named, repo)
    rows: list[tuple[Any, ...]] = []
    place: UUID | None = None
    if page["base"] is not None:
        rows = connection.execute(_NEWEST, (scope.org, repo, number, SHOWN)).fetchall()
        if release_text.opens(repo, page["base"], page["head"]):
            fork = connection.execute(_FORK, (number, scope.org, repo)).fetchone()
            place = release_wg(connection, scope) if fork is None else None
    return {
        "repo": repo,
        "number": number,
        **page,
        "right": shown_right(right),
        "release_wg": None if place is None else str(place),
        "newest": [view(row, conditions) for row in rows],
        "outside": None if named is None else named.shown(),
    }


def of_act(connection: Connection, scope: Scope, act: UUID) -> dict[str, Any]:
    """`GET /v1/orgs/{org}/person-acts/{act}`: one act of the person themselves and what came of it."""
    org_rights.require(connection, scope.person, org_rights.ORG_MEMBER, org_id=scope.org)
    row = connection.execute(_ONE, (act, scope.org, scope.person)).fetchone()
    if row is None:
        raise HubError("not_found")
    return {"act": view(row)}


def _ended(reason: str) -> dict[str, Any]:
    return {"state": "ended", "reason": reason, "act": None, "node_id": None}


def _older(connection: Connection, scope: Scope, asked: Asked, account: int) -> str | None:
    """Why an executor that names no record writes nothing (module docstring), None in a kept repository, where GitHub
    judges the write and the hub shows nothing for it."""
    if not outside.keeps(connection, scope.org, asked.repo):
        return rights.UNCONFIRMED
    rights.confirm(connection, scope.person, account, scope.now)
    return None


def _unproven(connection: Connection, scope: Scope, account: int, record: bytes) -> str | None:
    """Why the record an executor opened writes nothing, None when GitHub named exactly its account for it; the record
    and the account then stay as they are until the transaction ends (`rights.proven`)."""
    proven = rights.proven(connection, scope.person, record)
    if proven is None:
        return rights.UNCONFIRMED
    return None if proven == account else ACCOUNT_CHANGED


def _still_full(connection: Connection, agent: UUID, person: UUID) -> bool:
    """`fullaccess.still_full` as a plain answer: its refusal is about the agent, never about the device that asks."""
    try:
        fullaccess.still_full(connection, agent, person)
    except HubError:
        return False
    return True


def ask(  # noqa: PLR0912 - each reason to write nothing apart
    connection: Connection,
    request: UUID,
    account: int,
    record: bytes | None,
    *,
    switches: runs.Switches,
    now: datetime,
) -> dict[str, Any]:
    """`POST /v1/device/requests/{id}/person-act` (module docstring): the act to write now, exactly once, or why none
    is written any more. `record` is the signature of the record the executor opened, None from one of before. An act
    the person's agent signed (`agent_id`) writes nothing when that agent has no full access by now, whoever's key it
    signed with, and a revocation waits for this transaction."""
    row = connection.execute(_ASKED, (request,)).fetchone()
    if row is None:
        return _ended("replaced")
    act = dict(zip(_FIELDS, row, strict=True))
    if act["written_at"] is not None or act["outcome"] is not None:
        return _ended("written")
    asked = Asked(**{name: act[name] for name in Asked.__dataclass_fields__})
    scope = Scope(act["person_id"], act["org_id"], now, switches)
    if record is None:
        held = _older(connection, scope, asked, account)
    else:
        held = _unproven(connection, scope, account, record)
    if held is not None:
        return _ended(held)
    if asked.act in PULL_ACTS:
        target_of = (scope.person, scope.org, asked.repo, cast(int, asked.number))
        if outside.awaits(connection, *target_of, now=now):
            return _ended(READ_AWAITED)
    right = right_of(connection, scope, asked.repo, asked.number)
    judged, found = judge(connection, scope, asked, right)
    reason = judged.refusal
    if {act["account_id"], right.account} != {account}:
        reason = ACCOUNT_CHANGED  # the ordered, the judged and the proven account are one
    if not org_rights.can(connection, scope.person, org_rights.ORG_MEMBER, org_id=scope.org):
        reason = RIGHTS_LOST
    if reason is None and act["release_id"] is not None:
        from agent_hub.personacts import release  # noqa: PLC0415 - it stores its acts through this module

        reason = release.held(connection, act["id"], scope)
    elif reason is None and uncovered(judged.conditions, act["passed_over"], ordered=True):
        reason = "conditions_changed"
    if reason is None and act["agent_id"] is not None and not _still_full(connection, act["agent_id"], scope.person):
        reason = RIGHTS_LOST
    if reason is not None:
        return _ended(reason)
    connection.execute(_WRITTEN, (now, account, right.role, right.read_at, act["id"]))
    draft = found is not None and found.draft and asked.act in (MERGE, READY)
    return {"state": "write", "reason": None, "act": asked.sealed(), "node_id": act["node_id"] if draft else None}


def stands(connection: Connection, request: UUID, *, switches: runs.Switches, now: datetime) -> dict[str, Any]:
    """`POST /v1/device/requests/{id}/person-act` with `permitted`: whether the permission `ask` gave for the request
    still stands, asked by the executor directly before its write. It stands while the person is a member of the
    organization and, for an act the person's agent gave (`agent_id`), while that agent has full access
    (`fullaccess.still_full`, which a revocation waits for). `write` names the stored act again and gives no second
    permission: `written_at` stays. Anything else is `ended`: `rights_lost`, `written` once the outcome is known, and
    `not_permitted` for a request that holds no permission."""
    row = connection.execute(_ASKED, (request,)).fetchone()
    if row is None:
        return _ended("replaced")
    act = dict(zip(_FIELDS, row, strict=True))
    if act["outcome"] is not None:
        return _ended("written")
    if act["written_at"] is None:
        return _ended(NOT_PERMITTED)
    scope = Scope(act["person_id"], act["org_id"], now, switches)
    if not org_rights.can(connection, scope.person, org_rights.ORG_MEMBER, org_id=scope.org):
        return _ended(RIGHTS_LOST)
    if act["agent_id"] is not None and not _still_full(connection, act["agent_id"], scope.person):
        return _ended(RIGHTS_LOST)
    asked = Asked(**{name: act[name] for name in Asked.__dataclass_fields__})
    return {"state": "write", "reason": None, "act": asked.sealed(), "node_id": None}


def finish(connection: Connection, act: UUID, now: datetime) -> tuple[Any, ...]:
    """An act that writes nothing on GitHub is done with its order."""
    return cast(tuple[Any, ...], connection.execute(_FINISH, (DONE, now, act)).fetchone())


def record(connection: Connection, request: UUID, outcome: str, now: datetime) -> None:
    """The executor's outcome of the request, once; the pull request is read anew, by the reader or for the person
    (`outside`)."""
    row = connection.execute(_RECORD, (outcome, now, "done" if outcome == DONE else "failed", request)).fetchone()
    if row is None:
        return
    act = dict(zip(_FIELDS, row, strict=True))
    if act["number"] is not None:
        named = {"at": now, "org": act["org_id"], "repo": act["repo"], "number": act["number"]}
        connection.execute(_MOVED, named)
        outside.moved(connection, act["person_id"], act["org_id"], act["repo"], act["number"], now=now)
    audit(connection, row, "ended", now)


def unanswered(connection: Connection, now: datetime, limit: int) -> int:
    """End at most `limit` acts whose time to answer passed (`ANSWER_WITHIN`) as `act_unanswered`; how many."""
    connection.execute(_STATE)
    rows = connection.execute(_UNANSWERED, (ANSWER_WITHIN, now - ANSWER_WITHIN, limit)).fetchall()
    for row in rows:
        audit(connection, row, "ended", now)
    return len(rows)
