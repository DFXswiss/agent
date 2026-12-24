"""The checks of the release pull request and an admin's deliberate exception for those that did not pass (ADR-1821
section 12 with its amendment of 2026-12-24): neither stricter nor looser than GitHub, where an admin may merge with red
checks as long as GitHub itself does not require them.

- **Judged** (`read`, `Found`): the hub's own merge assessment of exactly the current head (`mergepolicy.assess` on the
  kept facts, as the merge executor's assessor takes it), the check runs and statuses the hub keeps of the head and of
  GitHub's merge commit (`hub.core_check`), and the ones that are missing: what the trusted lifecycle requires
  (`rules.checks.lifecycle_open`), the declared release gate and the contexts GitHub requires (`release.rules`).
  `state` is one word: `unread` (no fresh facts of the head), `unclear` (the facts name a failure, a wait or a gap the
  hub cannot name, or more than `MAX_OPEN` checks), `running`, `missing`, `red` or `green`. `open` names every check
  that did not pass, by `label`, with its state.
- **Refused** (`refusal`): the one reason why the release takes no approval as it stands, None when nothing holds it.
  The page's overview (`overview.view`) and the approval route (`admit`) ask the same function, so the page is never
  the only guard.
- **Withheld** (`withheld`): why this person can give no exception: not registered as an admin of the organization on
  the platform (`exception_not_admin`; never derived from GitHub, a grant or a platform role), no fresh read of what
  GitHub requires (`github_rules_unread`), or a check that did not pass is one GitHub requires
  (`github_requires_checks`, with the names): GitHub lets only an actor of its bypass list through there, and the hub's
  App is none.
- **Admitted** (`admit`): an approval with an exception passes on `red`, `running` and `missing` when it is not withheld
  and its list names every check that did not pass (`exception_mismatch`); a name that passed meanwhile needs no
  exception and is not stored. One without an exception passes only on `green`. `unread`, `unclear` and every blocker
  that is no check are never excepted.
- **Stored** (`store`): with the verified passkey approval, in its transaction, append-only (`hub.release_exception`):
  the checks with their states, the role and the read of GitHub's rules that justified it; audited
  (`pr.release_exception`).
- **Used** (`excepted`): the merge executor asks it after its assessor and again in the transaction right before the
  write. It lets the assessment pass only for a request of origin `release` of the governed base with `gate.REQUIRED`
  counting approvals whose newest exception for exactly its head holds, only when nothing but the checks failed
  (`EXCEPTED`, and `not_mergeable` where GitHub's own word is `unstable`, which says the same: `hubfacts.UNSTABLE`).
  An exception holds only while its person is still an admin and GitHub's rules, read freshly, require none of the open
  checks, and only while it names every check that did not pass: any other one or a new head voids it. The workgroup's
  other criteria are asked again without the checks (`constraints.hold_but_checks`), and the executor's own checks
  (`gate.check_merge`, the lease, the freeze) follow as for every request. No rule of GitHub is bypassed. Where GitHub
  answers something else than `unstable`, the excepted checks are not what holds the merge: the assessment then fails
  for `not_mergeable` alone.
- **Approved again** (`renewable`): a merge request refused because of its checks, or of GitHub's word on the merge
  they go into, does not use its release request up. While the text is valid and nothing moved, the same text takes
  one more approval with a new gesture (`approvals.approve`), under every rule above: with an admin's exception, or
  without one once the checks passed. A key that approved before adds no approval, only its exception.
"""

from __future__ import annotations

import json
from collections.abc import Collection, Iterable, Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Any, cast
from uuid import UUID

import psycopg

from agent_hub.audit.chain import MAX_DETAIL_TEXT, AuditRow, append_audit
from agent_hub.automerge.hubfacts import UNSTABLE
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
from agent_hub.release import gate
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
"""The most checks one exception names (`hub.release_exception.checks`); more are `unclear`."""
EXCEPTED = frozenset({constraints.NOT_GREEN, "checks", "release_gate"})
"""The blockers an exception lifts: the checks of the head in the words of the workgroup's criteria and of the merge
assessment, whose `release_gate` is the commit status that sums the same checks up. Never another one."""
UNMERGEABLE = "not_mergeable"
"""GitHub does not call the head `clean`. With an open check it does not require it says `unstable` and merges, so then
the blocker is the checks' own (`_blocking`); a conflict, a missing review or anything else stays a blocker."""
NAMED = frozenset({"draft", UNMERGEABLE, "changes_requested", "migrations"})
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
RENEWABLE = EXCEPTED | {UNMERGEABLE, MISMATCH, NOT_ADMIN, RULES_UNREAD, REQUIRED}
"""The blockers of a refused merge request after which the same release text may be approved again."""
_STORED = (
    "SELECT DISTINCT ON (e.approval_id) r.head, r.number, e.person_id, e.checks, a.fingerprint"
    " FROM hub.release_request r JOIN hub.release_exception e ON e.release_id = r.id AND e.head = r.head"
    " JOIN hub.release_approval a ON a.id = e.approval_id"
    " JOIN hub.approval_passkey p ON p.credential_id = a.credential_id AND p.user_id = a.person_id"
    " AND p.retired_at IS NULL"
    " WHERE r.merge_request_id = %s AND r.org_id = %s AND r.state = 'ordered'"
    " ORDER BY e.approval_id, e.at DESC, e.id DESC"
)
"""The newest exception of each approval of the ordered release of a merge request whose passkey is still active."""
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
    """Every check that did not pass, by name; only in a state of `OPEN`, and empty when none could be named."""
    checks: tuple[Check, ...] = ()
    blockers: tuple[str, ...] = ()
    """The failing rules of the merge assessment other than the checks (`EXCEPTED`)."""
    method: str | None = None
    """The merge method the facts allow (`conditions.method_of`)."""
    rules: github.Rules | None = None
    """What GitHub requires on `main`, None without a fresh read."""
    fresh: bool = True
    """The facts of the head were fresh; False: nothing could be judged yet."""

    @property
    def names(self) -> tuple[str, ...]:
        return tuple(check.name for check in self.open)


@dataclass(frozen=True)
class Excepted:
    """The exception an approval carries: its checks and when the hub read what GitHub requires."""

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


def _counts(row: Sequence[Any], rows: Sequence[Sequence[Any]]) -> bool:
    """A check run or status that is a result of its commit: not the hub's own status, no placeholder, no canceller's
    skipped job and no run a newer one of its name on the same commit replaced (`pulls.derive`)."""
    sha, kind, workflow, name, status, conclusion, ident = row
    if kind == "status":
        return bool(name != rules.HUB_STATUS)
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


def listed(rows: Sequence[Sequence[Any]]) -> tuple[Check, ...]:
    """The checks of the rows of `CHECKS`, one per name with its worst state, the worst first."""
    found: dict[str, Check] = {}
    for row in rows:
        if _counts(row, rows):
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


def _unexplained(states: Collection[str], facts: dict[str, Any], gate: object, absent: bool) -> bool:
    """The facts say more than the named checks show: a failure, a wait or a gap no open check stands for, or workflow
    runs that did not read. The hub never lets a person except what it cannot name."""
    words = (facts.get("checks"), gate)
    return (
        _lifecycle(facts).get("read") is False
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
    if len(states) > MAX_OPEN or _unexplained(states, facts, gate, absent):
        return UNCLEAR
    return RUNNING if "running" in states else MISSING if "missing" in states else RED


def _blocking(failing: Iterable[str], facts: dict[str, Any], state: str) -> tuple[str, ...]:
    """The failing rules that are no check: without `EXCEPTED`, and without `UNMERGEABLE` where GitHub merges the head
    and only names its open checks (`hubfacts.UNSTABLE`), which `state` then says."""
    lifted = EXCEPTED | {UNMERGEABLE} if facts.get(UNSTABLE) is True and state != GREEN else EXCEPTED
    return tuple(code for code in failing if code not in lifted)


def read(connection: Connection, org: UUID, number: int, now: datetime) -> Found | None:
    """What the hub holds of the current head (module docstring): four indexed statements; None for a pull request that
    is not open or not kept."""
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
    items = listed(rows)
    pinned = Pinned("", REPO, number, BRANCH, head, engine.VERSION, 0, origin=ORIGIN, person=True)
    inputs, _origin = engine.inputs_of((ORIGIN, *row[:15]), pinned, now)
    if inputs.facts is None or row[5] is not True:
        return Found(head, UNREAD, checks=items, fresh=False)
    known = github.kept(connection, org, number, now)
    found = assess(inputs)
    failing = engine.failing(found)
    kept = cast(dict[str, Any], row[4])
    gate = kept[KEY].get("release_gate") if isinstance(kept.get(KEY), dict) else None
    items = completed(items, rows, head, kept, gate, () if known is None else known.required)
    state = _judged(items, kept, gate, failing)
    method = found.provenance.get("merge_method")
    return Found(
        head,
        state,
        open=tuple(item for item in items if item.state != "passed") if state in OPEN else (),
        checks=items,
        blockers=_blocking(failing, kept, state),
        method=method if isinstance(method, str) else None,
        rules=known,
    )


def refusal(found: Found | None) -> str | None:
    """The one reason why the head takes no approval without an exception, None when nothing holds it."""
    if found is None:
        return "not_open"
    if found.state == UNREAD:
        return "checks_unread"
    if found.blockers:
        return next((code for code in found.blockers if code in NAMED), BLOCKED)
    return None if found.state == GREEN else f"checks_{found.state}"


def withheld(found: Found, *, admin: bool) -> tuple[str, tuple[str, ...]] | None:
    """Why a person - `admin`: an admin of the organization now - can give no exception for the open checks of `found`,
    with the names of the checks GitHub requires; None when GitHub itself would let the merge through. A required check
    that was skipped holds nothing: GitHub takes it as passed."""
    if not admin:
        return NOT_ADMIN, ()
    if found.rules is None:
        return RULES_UNREAD, ()
    needed = tuple(
        check.name for check in found.open if check.context in found.rules.required and check.state != "skipped"
    )
    return (REQUIRED, needed) if needed else None


def _covered(check: Check, names: Collection[str]) -> bool:
    """`names` has the check, also as the bare name it had while it was missing (GitHub knows it by no other)."""
    return check.name in names or check.context in names


def admit(found: Found | None, head: str, named: Sequence[str] | None, *, admin: bool) -> Excepted | None:
    """The exception an approval of `head` carries, None without one; refuses everything else (module docstring)."""
    reason = refusal(found) if found is None or found.head == head else "checks_unread"
    if reason is None:
        return None  # nothing to except, also when the last open check passed since the person read the page
    if named is not None and found is not None and found.open and reason == f"checks_{found.state}":
        held = withheld(found, admin=admin)
        if held is not None:
            code = "forbidden" if held[0] == NOT_ADMIN else "conflict"
            detail: dict[str, Any] = {"reason": held[0]}
            if held[1]:
                detail["checks"] = list(held[1])
            raise HubError(code, detail=detail)
        if all(_covered(check, named) for check in found.open):
            return Excepted(found.open, cast(github.Rules, found.rules).read_at)
        reason = MISMATCH
    raise HubError("conflict", detail={"reason": reason})


def renewable(state: str, blockers: Collection[str] | None) -> bool:
    """Whether a merge request ended refused for nothing but its checks or GitHub's word on the merge (`RENEWABLE`),
    so its release text may be approved again (module docstring)."""
    return state == "refused" and bool(blockers) and RENEWABLE.issuperset(blockers or ())


def same(connection: Connection, release: UUID, given: int, found: Excepted | None) -> None:
    """Every earlier approval of the request must have excepted the checks this one does: one release, one exception."""
    if found is None or not given:
        return
    rows = connection.execute(_GIVEN, (release,)).fetchall()
    lists = [{str(item["name"]) for item in row[0]} for row in rows]
    if len(lists) != given or not all(_covered(check, names) for names in lists for check in found.checks):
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


def _given(connection: Connection, request: Pinned) -> list[tuple[UUID, frozenset[str]]]:
    """The person and the names of the newest exception of every counting approval of the ordered release of `request`,
    for exactly its head; none when fewer than the release needs carry one."""
    given = [
        (cast(UUID, row[2]), frozenset(str(check["name"]) for check in row[3]))
        for row in connection.execute(_STORED, (request.id, request.org)).fetchall()
        if (row[0], int(row[1])) == (request.head_sha, request.number) and gate.allowlisted(row[4])
    ]
    return given if len(given) >= gate.REQUIRED else []


def _voided(connection: Connection, org: UUID, found: Found, given: list[tuple[UUID, frozenset[str]]]) -> str | None:
    """Why fewer of the stored exceptions `given` than the release needs still hold for the open checks of `found`
    (the reason of the first that does not), None while enough do."""
    reasons: list[str] = []
    for person, names in given:
        held = withheld(found, admin=rights.org_role(connection, org, person) == ADMIN)
        if held is not None:
            reasons.append(held[0])
        elif not found.open or not all(_covered(check, names) for check in found.open):
            reasons.append(MISMATCH)
    return reasons[0] if len(given) - len(reasons) < gate.REQUIRED else None


def excepted(connection: Connection, request: Pinned, assessment: Assessment, now: datetime) -> Assessment:
    """The assessment the executor goes on with (module docstring, "Used"): a passing one with the method of the facts
    when the stored exceptions still hold for everything that failed; `FACTS_PENDING` alone when the head's facts are
    not fresh right now, so the request waits for them; `UNMERGEABLE` alone when the exceptions hold and GitHub's word
    on the merge is all that is left; else the failed one, with the reason why its exceptions no longer hold before its
    own blockers. Unchanged for a request without an exception."""
    failed = tuple(assessment.blockers or assessment.reasons)
    release = request.origin == ORIGIN and governs(request.repo, request.base)
    # `UNMERGEABLE` is judged below on the kept facts: `found.blockers` has it unless GitHub only names open checks
    if assessment.passes or not release or not failed or not (EXCEPTED | {UNMERGEABLE}).issuperset(failed):
        return assessment
    given = _given(connection, request)
    if not given or constraints.hold_but_checks(connection, request, now) is not None:
        return assessment
    found = read(connection, UUID(request.org), request.number, now)
    if found is None or found.head != request.head_sha:
        return assessment
    if not found.fresh:
        return replace(assessment, reasons=(FACTS_PENDING,), blockers=())
    if found.method is None or not {UNMERGEABLE}.issuperset(found.blockers):
        return assessment
    void = None if found.state == GREEN else _voided(connection, UUID(request.org), found, given)
    return _lifted(request, assessment, found, void)


def _lifted(request: Pinned, assessment: Assessment, found: Found, void: str | None) -> Assessment:
    """The assessment without its checks (`excepted`), or the failed one with `void`, why the exceptions no longer
    hold."""
    if void is not None:
        return replace(assessment, blockers=(void, *(assessment.blockers or assessment.reasons)))
    if found.blockers:
        return replace(assessment, reasons=found.blockers, blockers=found.blockers)
    return replace(assessment, passes=True, head_sha=request.head_sha, method=found.method, reasons=(), blockers=())
