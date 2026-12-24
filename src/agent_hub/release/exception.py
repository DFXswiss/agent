"""The checks of the release pull request and a person's deliberate exception for the red ones (ADR-1821 section 12).

- **Judged** (`read`, `Found`): the hub's own merge assessment of exactly the current head (`mergepolicy.assess` on the
  kept facts, as the merge executor's assessor takes it) and the check runs and statuses the hub keeps of the head and
  of GitHub's merge commit (`hub.core_check`). `state` is one word: `unread` (no fresh facts of the head), `running` (a
  check runs or waits), `missing` (a required workflow or the release gate has no run), `unclear` (the facts name a
  failure the hub cannot name, or more than `MAX_RED` checks), `red` or `green`. `red` names every check that did not
  pass, by `label`.
- **Refused** (`refusal`): the one reason why the release takes no approval as it stands, None when nothing holds it.
  The page's overview (`overview.view`) and the approval route (`admit`) ask the same function, so the page is never
  the only guard.
- **Admitted** (`admit`): an approval with an exception passes only on `red` and only when its list is exactly the red
  checks the hub holds for this head (`exception_mismatch`); one without an exception only on `green`. No other
  refusal is ever excepted.
- **Stored** (`store`): with the verified passkey approval, in its transaction, append-only (`hub.release_exception`),
  and audited (`pr.release_exception`: who, when, the pull request, the head and the names of the checks).
- **Used** (`excepted`): the merge executor asks it right after its assessor. It lets the assessment pass only for a
  request of origin `release` of the governed base whose every stored approval carries an exception for exactly its
  head, only when nothing but the checks failed (`EXCEPTED`), and only while every check that is red now is one of the
  excepted ones: a further red check, a running or missing one or a new head voids it. The workgroup's other criteria
  are asked again without the checks (`constraints.hold_but_checks`), and the executor's own checks (`gate.check_merge`,
  the lease, the freeze) follow as for every request. No rule of GitHub is touched.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Any, cast
from uuid import UUID

import psycopg

from agent_hub.audit.chain import MAX_DETAIL_TEXT, AuditRow, append_audit
from agent_hub.automerge.rules import checks as rules
from agent_hub.crypto.ids import uuid7
from agent_hub.errors import HubError
from agent_hub.evaluation import decide
from agent_hub.mergepolicy import constraints, engine
from agent_hub.mergepolicy.assess import assess
from agent_hub.mergepolicy.inputs import KEY
from agent_hub.merging.policy import Assessment, Pinned
from agent_hub.pulls.derive import FAILURE
from agent_hub.release.text import BRANCH, ORIGIN, REPO, governs

Connection = psycopg.Connection[Any]
AUDIT = "pr.release_exception"
UNREAD, RUNNING, MISSING, UNCLEAR, RED, GREEN = "unread", "running", "missing", "unclear", "red", "green"
MISMATCH = "exception_mismatch"
MAX_RED = 50
"""The most checks one exception names (`hub.release_exception.checks`); more red ones are `unclear`."""
EXCEPTED = frozenset({constraints.NOT_GREEN, "checks", "release_gate"})
"""The blockers an exception lifts: the checks of the head in the words of the workgroup's criteria and of the merge
assessment, whose `release_gate` is the commit status that sums the same checks up. Never another one."""
NAMED = frozenset({"draft", "not_mergeable", "changes_requested", "migrations"})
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
    " (SELECT COALESCE(jsonb_agg(e.checks), '[]'::jsonb) FROM hub.release_exception e"
    " WHERE e.release_id = r.id AND e.head = r.head)"
    " FROM hub.release_request r WHERE r.merge_request_id = %s AND r.org_id = %s AND r.state = 'ordered'"
)
"""The ordered release of a merge request with the number of its approvals and the lists of their exceptions."""
_GIVEN = "SELECT checks FROM hub.release_exception WHERE release_id = %s"


@dataclass(frozen=True)
class Check:
    """One check as the page shows it: `state` is `failed`, `running`, `skipped` or `passed`; `run` GitHub's ID of the
    check run (its page), None for a commit status."""

    name: str
    state: str
    run: int | None


@dataclass(frozen=True)
class Found:
    """What the hub holds of the current head of the release pull request (module docstring)."""

    head: str
    state: str
    red: tuple[str, ...]
    checks: tuple[Check, ...]
    blockers: tuple[str, ...]
    """The failing rules of the merge assessment other than the checks (`EXCEPTED`)."""
    method: str | None
    """The merge method the facts allow (`conditions.method_of`)."""


def label(workflow: str, name: str) -> str:
    """The name of a check on the page, in the exception and in the audit."""
    return f"{workflow} / {name}" if workflow else name


_ORDER = ("failed", "running", "skipped", "passed")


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
            )
            before = found.get(made.name)
            if before is None or _ORDER.index(made.state) < _ORDER.index(before.state):
                found[made.name] = made
    shown = {row[2] for row in rows if row[1] == "check_run" and found_state(found, row) not in (None, "passed")}
    for _sha, kind, workflow, _name, _status, conclusion, _ident in rows:
        # a workflow GitHub ended without a job of its own that says so (it never started): the suite is its only trace
        if kind == "check_suite" and workflow and conclusion in FAILURE and workflow not in shown:
            found[str(workflow)] = Check(str(workflow), "failed", None)
    return tuple(sorted(found.values(), key=lambda item: (_ORDER.index(item.state), item.name)))


def _judged(items: Sequence[Check], facts: dict[str, Any], gate: object, failing: Iterable[str]) -> str:
    """The state of the checks of a head with fresh facts (module docstring)."""
    if any(item.state == "running" for item in items):
        return RUNNING
    if facts.get("light_missing") is True or facts.get("checks") == "none" or gate == "missing":
        return MISSING
    if "pending" in (facts.get("checks"), gate):
        return RUNNING
    if gate is None:
        return UNREAD
    if not EXCEPTED & set(failing) and not any(item.state == "failed" for item in items):
        return GREEN
    named = sum(item.state != "passed" for item in items)
    return RED if 0 < named <= MAX_RED else UNCLEAR


def read(connection: Connection, org: UUID, number: int, now: datetime) -> Found | None:
    """What the hub holds of the current head (module docstring): three indexed statements; None for a pull request that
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
        return Found(head, UNREAD, (), items, (), None)
    found = assess(inputs)
    failing = engine.failing(found)
    kept = cast(dict[str, Any], row[4])
    gate = kept[KEY].get("release_gate") if isinstance(kept.get(KEY), dict) else None
    state = _judged(items, kept, gate, failing)
    red = tuple(sorted(item.name for item in items if item.state != "passed")) if state == RED else ()
    blockers = tuple(code for code in failing if code not in EXCEPTED)
    method = found.provenance.get("merge_method")
    return Found(head, state, red, items, blockers, method if isinstance(method, str) else None)


def refusal(found: Found | None) -> str | None:
    """The one reason why the head takes no approval without an exception, None when nothing holds it."""
    if found is None:
        return "not_open"
    if found.state == UNREAD:
        return "checks_unread"
    if found.blockers:
        return next((code for code in found.blockers if code in NAMED), BLOCKED)
    return None if found.state == GREEN else f"checks_{found.state}"


def admit(found: Found | None, head: str, named: Sequence[str] | None) -> tuple[str, ...]:
    """The checks an approval of `head` excepts (none without an exception); refuses everything else (module
    docstring)."""
    reason = refusal(found) if found is None or found.head == head else "checks_unread"
    if named is not None and reason in (None, "checks_red"):
        red = () if found is None else found.red
        if not red or tuple(sorted(named)) != red:
            reason = MISMATCH
        else:
            return red
    if reason is not None:
        raise HubError("conflict", detail={"reason": reason})
    return ()


def same(connection: Connection, release: UUID, given: int, names: tuple[str, ...]) -> None:
    """Every earlier approval of the request must have excepted the same checks: one release, one exception."""
    if not names or not given:
        return
    found = connection.execute(_GIVEN, (release,)).fetchall()
    if len(found) != given or any(tuple(row[0]) != names for row in found):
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
    names: tuple[str, ...],
    now: datetime,
) -> None:
    """Keep and audit the exception `names` of the verified approval `approval`, in its transaction (module
    docstring); nothing for an approval without one."""
    if not names:
        return
    connection.execute(
        "INSERT INTO hub.release_exception (id, approval_id, release_id, org_id, wg_id, person_id, number, head,"
        " checks, at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb, %s)",
        (
            UUID(uuid7(int(now.timestamp() * 1000))),
            approval,
            release,
            org,
            wg,
            person,
            number,
            head,
            json.dumps(list(names)),
            now,
        ),
    )
    texts = audited(names)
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
                    "count": len(names),
                    "checks": text,
                    "part": part,
                    "parts": len(texts),
                },
            ),
        )


def _allowed(connection: Connection, request: Pinned) -> frozenset[str]:
    """The checks every stored approval of the ordered release of `request` excepts for exactly its head."""
    row = connection.execute(_STORED, (request.id, request.org)).fetchone()
    if row is None or (row[0], int(row[1])) != (request.head_sha, request.number):
        return frozenset()
    given, lists = int(row[2]), cast(list[list[str]], row[3])
    if given < 1 or len(lists) != given:
        return frozenset()
    return frozenset.intersection(*(frozenset(names) for names in lists))


def excepted(connection: Connection, request: Pinned, assessment: Assessment, now: datetime) -> Assessment:
    """The assessment the executor goes on with (module docstring, "Used"): a passing one with the method of the facts
    when a stored exception covers exactly what failed, else `assessment` unchanged."""
    failed = frozenset(assessment.blockers or assessment.reasons)
    if assessment.passes or request.origin != ORIGIN or not governs(request.repo, request.base):
        return assessment
    if not failed or not failed <= EXCEPTED or constraints.hold_but_checks(connection, request, now) is not None:
        return assessment
    allowed = _allowed(connection, request)
    found = read(connection, UUID(request.org), request.number, now) if allowed else None
    if found is None or found.head != request.head_sha or found.state != RED or found.blockers:
        return assessment
    if not set(found.red) <= allowed or found.method is None:
        return assessment
    return replace(assessment, passes=True, head_sha=request.head_sha, method=found.method, reasons=(), blockers=())
