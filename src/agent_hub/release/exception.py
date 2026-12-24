"""The checks of the release pull request and an admin's deliberate exception for those that did not pass (ADR-1821
section 12 with its amendment of 2026-12-24): neither stricter nor looser than GitHub, where an admin may merge with red
checks as long as GitHub itself does not require them.

- **Judged** (`read`, `Found`): the hub's own merge assessment of exactly the current head (`mergepolicy.assess` on the
  kept facts, as the merge executor's assessor takes it), the check runs and statuses the hub keeps of the head and of
  GitHub's merge commit (`hub.core_check`), and the ones that are missing: what the trusted lifecycle requires
  (`rules.checks.lifecycle_open`), the declared release gate and the contexts GitHub requires (`release.rules`).
  `state` is one word: `unread` (no fresh facts of the head), `unclear` (the facts name a failure, a wait or a gap the
  hub cannot name, or more than `MAX_OPEN` checks), `running`, `missing`, `red` or `green`. `open` names every check
  that failed, is missing or runs, by `label`, with its state; the skipped ones, which GitHub takes as passed, only
  where nothing else explains why the head did not pass (`unpassed`). With `wg` also why that workgroup's own merge
  constraints hold the head (`Found.workgroup`, `constraints.hold_before_order`, the executor's own judgement).
- **Refused** (`refusal`): the one reason why the release takes no approval as it stands, None when nothing holds it.
  The page's overview (`overview.view`) and the approval route (`admit`) ask the same function, so the page is never
  the only guard.
- **Withheld** (`withheld`): why this person can give no exception: not registered as an admin of the organization on
  the platform (`exception_not_admin`; never derived from GitHub, a grant or a platform role), no fresh read of what
  GitHub requires (`github_rules_unread`), or a check that did not pass is one GitHub requires
  (`github_requires_checks`, with the names): GitHub lets only an actor of its bypass list through there, and the hub's
  App is none.
- **Admitted** (`admit`): an approval with an exception passes on `red`, `running` and `missing` when it is not withheld
  and its list names every check that did not pass, each in the state it has now or a worse one (`covered`,
  `exception_mismatch`): a check the person saw running and that is red now is another decision. A name that passed
  meanwhile needs no exception and is not stored. One without an exception passes only on `green`. `unread`, `unclear`
  and every blocker that is no check are never excepted.
- **Stored** (`store`): with the verified passkey approval, in its transaction, append-only (`hub.release_exception`):
  the checks with the states the hub holds, the role and the read of GitHub's rules that justified it; audited
  (`pr.release_exception`).
- **Used** (`excepted`): the merge executor asks it after its assessor and again in the transaction right before the
  write. It lets the assessment pass only for a request of origin `release` of the governed base, only when nothing but
  the checks (`EXCEPTED`) and GitHub's word on the merge failed and that word names no reason of its own
  (`release.merge_word`: `unstable` only says that a check GitHub does not require did not pass). Checks that did not
  all pass need the exception of every stored approval for exactly its head, only while every approver is still an admin
  and GitHub's rules, read freshly, require none of the open checks, and only while every open check is an excepted one
  in no worse state: any other one or a new head voids it. The workgroup's criteria are asked again, without the
  checks only where checks are excepted (`constraints.hold_but_checks`), and the executor's own checks
  (`gate.check_merge`, the lease, the freeze) follow as for every request. No rule of GitHub is bypassed. A refusal
  names GitHub's true reason instead of `not_mergeable`.
"""

from __future__ import annotations

import json
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Any, cast
from uuid import UUID

import psycopg

from agent_hub.audit.chain import MAX_DETAIL_TEXT, AuditRow, append_audit
from agent_hub.automerge.rules import checks as rules
from agent_hub.crypto.encoding import format_time
from agent_hub.crypto.ids import uuid7
from agent_hub.errors import HubError
from agent_hub.evaluation import decide
from agent_hub.mergepolicy import constraints, engine
from agent_hub.mergepolicy.assess import assess
from agent_hub.mergepolicy.inputs import KEY, declared
from agent_hub.merging.policy import FACTS_PENDING, Assessment, Pinned
from agent_hub.orgs import rights
from agent_hub.pulls.derive import FAILURE
from agent_hub.release import merge_word
from agent_hub.release import rules as github
from agent_hub.release.text import BRANCH, ORIGIN, REPO, governs

Connection = psycopg.Connection[Any]
AUDIT = "pr.release_exception"
UNREAD, RUNNING, MISSING, UNCLEAR, RED, GREEN = "unread", "running", "missing", "unclear", "red", "green"
OPEN = frozenset({RUNNING, MISSING, RED})
"""The states whose checks an exception may name."""
MISMATCH = "exception_mismatch"
NOT_ADMIN = "exception_not_admin"
RULES_UNREAD = "github_rules_unread"
REQUIRED = "github_requires_checks"
ADMIN = "admin"
"""The role of the organization that may give an exception (`rights.org_role`), set explicitly by an admin."""
MAX_OPEN = 50
"""The most checks one exception names (`hub.release_exception.checks`, `unpassed`); more are `unclear`."""
EXCEPTED = frozenset({constraints.NOT_GREEN, "checks", "release_gate"})
"""The blockers an exception lifts: the checks of the head in the words of the workgroup's criteria and of the merge
assessment, whose `release_gate` is the commit status that sums the same checks up. Never another one."""
UNMERGEABLE = "not_mergeable"
"""The assessment's one rule for GitHub's word on the merge; `merge_word.reasons` says what that word means."""
NAMED = frozenset(
    {
        "draft",
        UNMERGEABLE,
        "changes_requested",
        "migrations",
        merge_word.REVIEW,
        merge_word.UNCLEAR,
        merge_word.BLOCKED,
        merge_word.BEHIND,
    }
)
"""The other blockers with a reason of their own; every further one is `BLOCKED`."""
BLOCKED = "release_blocked"
_REPO = "SELECT id FROM hub.core_repo WHERE org_id = %s AND full_name = %s AND unlisted_at IS NULL AND coordinated"
CHECKS = (
    "SELECT k.head_sha, k.kind, k.workflow, k.name, k.status, k.conclusion, k.github_id FROM hub.core_check k"
    " WHERE k.repo_id = %(repo)s AND k.head_sha = ANY(ARRAY[%(head)s::text, (SELECT f.merge_sha FROM"
    " hub.core_pull_facts f WHERE f.repo_id = %(repo)s AND f.number = %(number)s AND f.head_sha = %(head)s)])"
)
"""The kept checks of the head and of the merge commit the facts of exactly that head name: a range of the unique key
`(repo_id, head_sha, kind, workflow, name)` for each."""
_STORED = (
    "SELECT r.head, r.number, (SELECT count(*) FROM hub.release_approval a WHERE a.release_id = r.id),"
    " (SELECT COALESCE(jsonb_agg(jsonb_build_object('person', e.person_id, 'checks', e.checks)), '[]'::jsonb)"
    " FROM hub.release_exception e WHERE e.release_id = r.id AND e.head = r.head)"
    " FROM hub.release_request r WHERE r.merge_request_id = %s AND r.org_id = %s AND r.state = 'ordered'"
)
"""The ordered release of a merge request with the number of its approvals and their exceptions."""
_GIVEN = "SELECT checks FROM hub.release_exception WHERE release_id = %s"


@dataclass(frozen=True)
class Check:
    """One check as the page shows it: `state` is one of `_ORDER`; `run` GitHub's ID of the check run (its page), None
    for a commit status and a missing one; `context` the name GitHub knows it by, None for a whole workflow."""

    name: str
    state: str
    run: int | None
    context: str | None = None


@dataclass(frozen=True)
class Found:
    """What the hub holds of the current head of the release pull request (module docstring)."""

    head: str
    state: str
    open: tuple[Check, ...] = ()
    """The checks an exception names (`unpassed`); only in a state of `OPEN`, and empty when none could be named."""
    checks: tuple[Check, ...] = ()
    blockers: tuple[str, ...] = ()
    """The failing rules of the merge assessment other than the checks (`EXCEPTED`), then `merge`."""
    method: str | None = None
    """The merge method the facts allow (`conditions.method_of`)."""
    rules: github.Rules | None = None
    """What GitHub requires on `main`, None without a fresh read."""
    fresh: bool = True
    """The facts of the head were fresh; False: nothing could be judged yet."""
    merge: tuple[str, ...] = ()
    """Why GitHub does not merge the head (`merge_word.reasons`), in place of `UNMERGEABLE`."""
    workgroup: str | None = None
    """Why the asking workgroup's own merge constraints hold the head, None when they do not or were not asked."""

    @property
    def names(self) -> tuple[str, ...]:
        return tuple(check.name for check in self.open)


@dataclass(frozen=True)
class Excepted:
    """The exception an approval carries: its checks as the hub holds them, and when it read what GitHub requires."""

    checks: tuple[Check, ...]
    rules_read_at: datetime


def label(workflow: str, name: str) -> str:
    """The name of a check on the page, in the exception and in the audit."""
    return f"{workflow} / {name}" if workflow else name


_ORDER = ("failed", "missing", "running", "skipped", "passed")


def _worse(check: Check, before: Check | None) -> bool:
    return before is None or _ORDER.index(check.state) < _ORDER.index(before.state)


def _sorted(found: dict[str, Check]) -> tuple[Check, ...]:
    return tuple(sorted(found.values(), key=lambda item: (_ORDER.index(item.state), item.name)))


def _state(kind: str, status: str, conclusion: str | None) -> str:
    if kind == "status":
        if conclusion is None or conclusion == "pending" or status == "pending":
            return "running"
        return "passed" if conclusion == "success" else "failed"
    if status != "completed":
        return "running"
    if conclusion == "success":
        return "passed"
    return "skipped" if conclusion in rules.GOOD_CONCLUSIONS else "failed"


def _counts(row: Sequence[Any], rows: Sequence[Sequence[Any]], required: Collection[str]) -> bool:
    """A check run or status that is a result of its commit: not the hub's own status unless GitHub requires it
    (`required`), no placeholder, no canceller's skipped job and no run a newer one of its name on the same commit
    replaced (`pulls.derive`)."""
    sha, kind, workflow, name, status, conclusion, ident = row
    if kind == "status":
        return name != rules.HUB_STATUS or name in required
    run = {"name": name, "status": status, "conclusion": conclusion}
    if kind != "check_run" or rules.documented_skip(run, frozenset()):
        return False
    return not any(
        other[0] == sha
        and other[1] == kind
        and other[3] == name
        and other[6] > ident
        and (other[2] == workflow or "" in (workflow, other[2]))
        for other in rows
    )


def found_state(found: dict[str, Check], row: Sequence[Any]) -> str | None:
    """The state the check of a row of `CHECKS` has among the found ones; None for a row that is no result."""
    item = found.get(label(str(row[2]), str(row[3])))
    return None if item is None else item.state


def listed(rows: Sequence[Sequence[Any]], required: Collection[str] = ()) -> tuple[Check, ...]:
    """The checks of the rows of `CHECKS`, one per name with its worst state, the worst first; `required`: the contexts
    GitHub requires."""
    found: dict[str, Check] = {}
    for row in rows:
        if _counts(row, rows, required):
            _sha, kind, workflow, name, status, conclusion, ident = row
            made = Check(
                label(str(workflow), str(name)),
                _state(str(kind), str(status), conclusion),
                int(ident) if kind == "check_run" else None,
                str(name),
            )
            if _worse(made, found.get(made.name)):
                found[made.name] = made
    shown = {row[2] for row in rows if row[1] == "check_run" and found_state(found, row) not in (None, "passed")}
    for _sha, kind, workflow, _name, _status, conclusion, _ident in rows:
        # a workflow GitHub ended without a job of its own that says so (it never started): the suite is its only trace
        if kind == "check_suite" and workflow and conclusion in FAILURE and workflow not in shown:
            found[str(workflow)] = Check(str(workflow), "failed", None)
    return _sorted(found)


def _lifecycle(facts: dict[str, Any]) -> dict[str, Any]:
    kept = facts.get(rules.LIFECYCLE_OPEN)
    return kept if isinstance(kept, dict) else {}


def completed(
    items: Sequence[Check],
    rows: Sequence[Sequence[Any]],
    head: str,
    facts: dict[str, Any],
    *,
    gate: object,
    required: Sequence[str],
) -> tuple[Check, ...]:
    """`items` with the checks no row shows: the ones the trusted lifecycle requires and that have no run or whose
    workflow still runs (`rules.LIFECYCLE_OPEN`), the declared release gate unless the facts say it passed, and the
    contexts GitHub requires (`required`) - the last two on the head itself, where GitHub looks for them."""
    ran = [row for row in rows if row[1] in ("check_run", "status")]
    at_head = {str(row[3]) for row in ran if row[0] == head}
    gates = () if gate == "success" else declared(REPO, BRANCH)
    kept = _lifecycle(facts)
    missing = [name for name in (*gates, *required) if name not in at_head]
    missing += [
        name for name in kept.get("missing", []) if not any(rules.check_matches(str(row[3]), name) for row in ran)
    ]
    found = {item.name: item for item in items}
    for check in (
        *(Check(name, "missing", None, name) for name in missing),
        *(Check(path, "running", None) for path in kept.get("running", [])),
    ):
        if _worse(check, found.get(check.name)):
            found[check.name] = check
    return _sorted(found)


def unpassed(items: Iterable[Check]) -> tuple[Check, ...]:
    """The checks a person decides on: the failed, missing and running ones. GitHub takes a skipped check as passed, so
    the skipped ones are named only when they are all there is."""
    left = [item for item in items if item.state != "passed"]
    return tuple(item for item in left if item.state != "skipped") or tuple(left)


def _unexplained(states: Collection[str], facts: dict[str, Any], gate: object, absent: bool) -> bool:
    """The facts say more than the checks of the head show: a failure, a wait or a gap none of them stands for, or
    workflow runs that did not read. The hub never lets a person except what it cannot name. `red_checks` counts no
    skipped check, so only a failed one explains it; `checks` counts a skipped one as a failure."""
    words = (facts.get("checks"), gate)
    return (
        _lifecycle(facts).get("read") is False
        or (facts.get("red_checks") is True and "failed" not in states)
        or ("failure" in words and not {"failed", "skipped"} & set(states))
        or (absent and "missing" not in states)
        or (facts.get("light_missing") is True and not _lifecycle(facts))
        or ("pending" in words and not {"running", "missing"} & set(states))
    )


def _judged(items: Sequence[Check], facts: dict[str, Any], gate: object, failing: Iterable[str]) -> str:
    """The state of the checks of a head with fresh facts (module docstring)."""
    if gate is None:
        return UNREAD
    states = [item.state for item in items if item.state != "passed"]
    absent = facts.get("light_missing") is True or facts.get("checks") == "none" or gate == "missing"
    waits = "pending" in (facts.get("checks"), gate)
    if not (EXCEPTED & set(failing) or {"failed", "missing", "running"} & set(states) or absent or waits):
        return GREEN
    if not states:  # nothing to name: the state says why the release waits, and no exception can name it
        return MISSING if absent else RUNNING if waits else UNCLEAR
    if len(unpassed(items)) > MAX_OPEN or _unexplained(states, facts, gate, absent):
        return UNCLEAR
    return RUNNING if "running" in states else MISSING if "missing" in states else RED


def needed(items: Iterable[Check], known: github.Rules | None) -> tuple[str, ...]:
    """The names of the checks that did not pass and that GitHub requires. One that was skipped holds nothing: GitHub
    takes it as passed."""
    if known is None:
        return ()
    open_ = (item for item in items if item.state not in ("skipped", "passed"))
    return tuple(item.name for item in open_ if item.context in known.required)


def read(connection: Connection, org: UUID, number: int, now: datetime, wg: UUID | None = None) -> Found | None:
    """What the hub holds of the current head (module docstring): four indexed statements, and with `wg` at most two
    more for that workgroup's own constraints; None for a pull request that is not open or not kept."""
    repo = connection.execute(_REPO, (org, REPO)).fetchone()
    row = (
        None
        if repo is None
        else connection.execute(decide.row_statement(classes=False, records=False), (repo[0], number)).fetchone()
    )
    if repo is None or row is None or row[18] != "open":
        return None
    head = str(row[2])
    rows = connection.execute(CHECKS, {"repo": repo[0], "head": head, "number": number}).fetchall()
    known = github.kept(connection, org, number, now)
    items = listed(rows, () if known is None else known.required)
    pinned = Pinned("", REPO, number, BRANCH, head, engine.VERSION, 0, origin=ORIGIN, person=True, org=str(org))
    inputs, _origin = engine.inputs_of((ORIGIN, *row[:15]), pinned, now)
    if inputs.facts is None or row[5] is not True:
        return Found(head, UNREAD, checks=items, fresh=False)
    found = assess(inputs)
    failing = engine.failing(found)
    kept = cast(dict[str, Any], row[4])
    gate = kept[KEY].get("release_gate") if isinstance(kept.get(KEY), dict) else None
    items = completed(items, rows, head, kept, gate=gate, required=() if known is None else known.required)
    state = _judged(items, kept, gate, failing)
    others = tuple(code for code in failing if code not in EXCEPTED and code != UNMERGEABLE)
    merge: tuple[str, ...] = ()
    if UNMERGEABLE in failing:
        merge = merge_word.reasons(kept, others=others, checks=bool(needed(items, known)), rules=known)
    method = found.provenance.get("merge_method")
    held = None if wg is None else constraints.hold_before_order(connection, wg, pinned, now, green=state == GREEN)
    return Found(
        head,
        state,
        open=unpassed(items) if state in OPEN else (),
        checks=items,
        blockers=(*others, *(code for code in merge if code not in others)),
        merge=merge,
        method=method if isinstance(method, str) else None,
        rules=known,
        workgroup=held,
    )


def refusal(found: Found | None) -> str | None:
    """The one reason why the head takes no approval without an exception, None when nothing holds it: what no exception
    lifts first - the head's own blockers, then the workgroup's constraints -, the checks last."""
    if found is None:
        return "not_open"
    if found.state == UNREAD:
        return "checks_unread"
    if found.blockers:
        return next((code for code in found.blockers if code in NAMED), BLOCKED)
    if found.workgroup is not None:
        return found.workgroup
    return None if found.state == GREEN else f"checks_{found.state}"


def withheld(found: Found, *, admin: bool) -> tuple[str, tuple[str, ...]] | None:
    """Why a person - `admin`: an admin of the organization now - can give no exception for the open checks of `found`,
    with the names of the checks GitHub requires (`needed`); None when GitHub itself would let the merge through."""
    if not admin:
        return NOT_ADMIN, ()
    if found.rules is None:
        return RULES_UNREAD, ()
    names = needed(found.open, found.rules)
    return (REQUIRED, names) if names else None


def confirmed(checks: Iterable[tuple[str, str]]) -> dict[str, str]:
    """The names an approval excepts with the states the person confirmed; of a name given twice the better state, so
    it never allows more than either."""
    found: dict[str, str] = {}
    for name, state in checks:
        if name not in found or _ORDER.index(state) > _ORDER.index(found[name]):
            found[name] = state
    return found


def covered(check: Check, given: Mapping[str, str]) -> bool:
    """`given`, the excepted names with their states, has the check in the state it has now or in a worse one: what got
    better since (`_ORDER`, a failed check that runs again, one that passed) is still what the person decided on, what
    got worse is not. A bare context stands for a check only when it was excepted as `missing`: GitHub knows a check
    that never ran by no other name, while the name of a check that did run belongs to its workflow alone."""
    before = given.get(check.name)
    if before is None and check.context is not None and given.get(check.context) == "missing":
        before = "missing"
    return before is not None and _ORDER.index(check.state) >= _ORDER.index(before)


def admit(found: Found | None, head: str, given: Mapping[str, str] | None, *, admin: bool) -> Excepted | None:
    """The exception an approval of `head` carries, None without one; refuses everything else (module docstring).
    `given`: the checks the person excepts with the states the page showed."""
    reason = refusal(found) if found is None or found.head == head else "checks_unread"
    if reason is None:
        return None  # nothing to except, also when the last open check passed since the person read the page
    if given is not None and found is not None and found.open and reason == f"checks_{found.state}":
        held = withheld(found, admin=admin)
        if held is not None:
            code = "forbidden" if held[0] == NOT_ADMIN else "conflict"
            detail: dict[str, Any] = {"reason": held[0]}
            if held[1]:
                detail["checks"] = list(held[1])
            raise HubError(code, detail=detail)
        if all(covered(check, given) for check in found.open):
            return Excepted(found.open, cast(github.Rules, found.rules).read_at)
        reason = MISMATCH
    raise HubError("conflict", detail={"reason": reason})


def _states(checks: Iterable[Mapping[str, Any]]) -> dict[str, str]:
    """The names of a stored exception with their states."""
    return {str(item["name"]): str(item["state"]) for item in checks}


def same(connection: Connection, release: UUID, given: int, found: Excepted | None) -> None:
    """Every earlier approval of the request must have excepted the checks this one does: one release, one exception."""
    if found is None or not given:
        return
    lists = [_states(row[0]) for row in connection.execute(_GIVEN, (release,)).fetchall()]
    if len(lists) != given or not all(covered(check, states) for states in lists for check in found.checks):
        raise HubError("conflict", detail={"reason": MISMATCH})


def audited(names: Sequence[str]) -> list[str]:
    """The names as JSON arrays in printable ASCII of at most `MAX_DETAIL_TEXT` characters each (an audit value is one
    flat string): as many names per text as fit, a longer single name cut with `...`."""
    texts: list[list[str]] = [[]]
    for name in names:
        kept, size = name, len(name)
        while len(json.dumps([kept])) > MAX_DETAIL_TEXT:
            size -= 1
            kept = name[:size] + "..."
        if texts[-1] and len(json.dumps([*texts[-1], kept])) > MAX_DETAIL_TEXT:
            texts.append([])
        texts[-1].append(kept)
    return [json.dumps(part) for part in texts if part]


def store(
    connection: Connection,
    *,
    approval: UUID,
    release: UUID,
    org: UUID,
    wg: UUID,
    person: UUID,
    number: int,
    head: str,
    found: Excepted | None,
    now: datetime,
) -> None:
    """Keep and audit the exception `found` of the verified approval `approval`, in its transaction (module docstring);
    nothing for an approval without one."""
    if found is None:
        return
    connection.execute(
        "INSERT INTO hub.release_exception (id, approval_id, release_id, org_id, wg_id, person_id, number, head,"
        " checks, role, rules_read_at, at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb, %s, %s, %s)",
        (
            UUID(uuid7(int(now.timestamp() * 1000))),
            approval,
            release,
            org,
            wg,
            person,
            number,
            head,
            json.dumps([{"name": check.name, "state": check.state} for check in found.checks]),
            ADMIN,
            found.rules_read_at,
            now,
        ),
    )
    texts = audited([f"{check.state}: {check.name}" for check in found.checks])
    for part, text in enumerate(texts, start=1):
        append_audit(
            connection,
            AuditRow(
                at=now,
                actor_kind="user",
                actor_id=person,
                action=AUDIT,
                result="ok",
                org_id=org,
                wg_id=wg,
                target_kind="release_request",
                target_id=str(release),
                detail={
                    "pull": number,
                    "head": head,
                    "count": len(found.checks),
                    "checks": text,
                    "part": part,
                    "parts": len(texts),
                    "role": ADMIN,
                    "rules_read_at": format_time(found.rules_read_at),
                },
            ),
        )


def _given(connection: Connection, request: Pinned) -> list[tuple[UUID, dict[str, str]]]:
    """The person and the excepted checks with their states of every stored approval of the ordered release of
    `request`, for exactly its head; none when one of them carries no exception."""
    row = connection.execute(_STORED, (request.id, request.org)).fetchone()
    if row is None or (row[0], int(row[1])) != (request.head_sha, request.number):
        return []
    kept = cast(list[dict[str, Any]], row[3])
    return [(UUID(item["person"]), _states(item["checks"])) for item in kept] if len(kept) == int(row[2]) else []


def _voided(connection: Connection, org: UUID, found: Found, given: list[tuple[UUID, dict[str, str]]]) -> str | None:
    """Why the stored exceptions `given` no longer hold for the open checks of `found`, None while they do. Where only
    skipped checks are left of it, everything the person decided on passed, and GitHub takes a skipped one as
    passed."""
    held = withheld(found, admin=all(rights.org_role(connection, org, person) == ADMIN for person, _checks in given))
    if held is not None:
        return held[0]
    left = [check for check in found.open if check.state != "skipped"]
    holds = found.open and all(covered(check, states) for _person, states in given for check in left)
    return None if holds else MISMATCH


def _named(failed: Sequence[str], found: Found) -> tuple[str, ...]:
    """The failing rules `failed` with GitHub's true reasons in place of `UNMERGEABLE`; the head's own refusal when
    nothing else is left (its checks changed since the assessment)."""
    if UNMERGEABLE not in failed:
        return tuple(failed)
    kept = [code for code in failed if code != UNMERGEABLE]
    kept += [code for code in found.merge if code not in kept]
    return tuple(kept) or (refusal(found) or BLOCKED,)


def excepted(connection: Connection, request: Pinned, assessment: Assessment, now: datetime) -> Assessment:
    """The assessment the executor goes on with (module docstring, "Used"): a passing one with the method of the facts
    when nothing but excepted checks failed; `FACTS_PENDING` alone when the head's facts are not fresh right now, so the
    request waits for them; else the failed one with GitHub's true reasons (`_named`), and before them the reason why
    its exceptions no longer hold. Unchanged for every request but a release's."""
    failed = tuple(assessment.blockers or assessment.reasons)
    release = request.origin == ORIGIN and governs(request.repo, request.base)
    excepting = (EXCEPTED | {UNMERGEABLE}).issuperset(failed)
    if assessment.passes or not release or not failed or not (excepting or UNMERGEABLE in failed):
        return assessment
    found = read(connection, UUID(request.org), request.number, now)
    if found is None or found.head != request.head_sha:
        return assessment
    if not found.fresh:
        return replace(assessment, reasons=(FACTS_PENDING,), blockers=()) if excepting else assessment
    named = _named(failed, found)
    refused = replace(assessment, reasons=_named(assessment.reasons, found), blockers=named)
    green = found.state == GREEN
    liftable = excepting and found.method is not None
    if not liftable or constraints.hold_but_checks(connection, request, now, green=green) is not None:
        return refused
    void = None
    if not green:
        given = _given(connection, request)
        if not given:
            return refused
        void = _voided(connection, UUID(request.org), found, given)
    return _lifted(request, refused, found, void)


def _lifted(request: Pinned, assessment: Assessment, found: Found, void: str | None) -> Assessment:
    """The assessment without its checks (`excepted`), or the failed one with `void`, why the exceptions no longer
    hold, or with what else holds the merge."""
    if void is not None:
        return replace(assessment, blockers=(void, *(assessment.blockers or assessment.reasons)))
    if found.blockers:
        return replace(assessment, reasons=found.blockers[:1], blockers=found.blockers)
    return replace(assessment, passes=True, head_sha=request.head_sha, method=found.method, reasons=(), blockers=())
