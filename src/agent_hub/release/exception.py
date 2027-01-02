"""The checks of the release pull request and an admin's deliberate exception for those that did not pass (ADR-1821
section 12 with its amendment of 2026-12-24): neither stricter nor looser than GitHub, where an admin may merge with red
checks as long as GitHub itself does not require them.

- **Judged** (`read`, `Found`): the hub's own merge assessment of exactly the current head (`mergepolicy.assess` on the
  kept facts, as the merge executor's assessor takes it), the check runs and statuses the hub keeps of the head and of
  GitHub's merge commit (`hub.core_check`), and the ones that are missing: what the trusted lifecycle requires
  (`rules.checks.lifecycle_open`), the release gate and the contexts GitHub requires (`release.rules`).
  `state` is one word: `unread` (no fresh facts of the head), `unclear` (the facts name a failure, a wait or a gap the
  hub cannot name, or more than `MAX_OPEN` checks), `running`, `missing`, `red` or `green`. `open` names every check
  that failed, is missing or runs, by `label`, with its state; the skipped ones, which GitHub takes as passed, only
  where nothing else explains why the head did not pass (`unpassed`). The runs of a workflow the trusted lifecycle
  ignores and the skipped runs of a workflow the base deleted (`rules.checks.IGNORED`) are left out as the merge
  leaves them out, unless GitHub requires their name, the latter only while the hub's own row says skipped too; one
  newer than the facts counts until the next build. With `wg`
  also why that workgroup's own merge constraints hold the head (`Found.workgroup`, `constraints.hold_before_order`,
  the executor's own judgement).
- **Refused** (`refusal`): the one reason why the release takes no approval as it stands, None when nothing holds it.
  The missing approving review is none (`merge_word.REVIEW`, the workgroup's `constraints.APPROVALS`): the approval
  itself gives it (`release.review`), and the merge waits for it.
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
  all pass need the exception of the approval that ordered the merge for exactly its head: an exception belongs to the
  approval it was given with, and the newest approval of a key counts, so one given again after a refusal
  (`release.review`) brings its own or none; with a threshold of several keys that is asked of each. It holds only while
  every approver is still an admin and GitHub's rules, read freshly, require none of the open checks, and only while
  every open check is an excepted one in no worse state: any other one or a new head voids it. The workgroup's criteria
  are asked again, without the checks only where checks are excepted (`constraints.hold_but_checks`), and the executor's
  own checks (`gate.check_merge`, the lease, the freeze) follow as for every request. No rule of GitHub is bypassed. A
  missing review is never lifted: it is all that is left of the assessment then, and the executor waits for it
  (`merging.executor._review_wait`) and asks the exception anew at the next look. A refusal names GitHub's true reason
  instead of `not_mergeable`.
"""

from __future__ import annotations

import json
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Any, cast
from uuid import UUID

import psycopg

from agent_hub.audit.chain import MAX_DETAIL_TEXT, AuditRow, hold
from agent_hub.automerge.rules import checks as rules
from agent_hub.crypto.encoding import format_time
from agent_hub.crypto.ids import uuid7
from agent_hub.errors import HubError
from agent_hub.evaluation import decide
from agent_hub.mergepolicy import constraints, engine
from agent_hub.mergepolicy.assess import assess
from agent_hub.mergepolicy.inputs import GATE_ASKED, GATE_STATUS, KEY
from agent_hub.merging.policy import FACTS_PENDING, Assessment, Pinned
from agent_hub.orgs import rights
from agent_hub.pulls.derive import APART, FAILURE
from agent_hub.release import gate as release_gate
from agent_hub.release import merge_word
from agent_hub.release import rules as github
from agent_hub.release.text import BRANCH, ORIGIN, governs, repo_now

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
LIFTABLE = EXCEPTED | {UNMERGEABLE, constraints.APPROVALS}
"""What may fail beside each other where an exception is judged: the checks, GitHub's word on the merge and the missing
approval, which the executor waits for."""
FORK = "fork"
NAMED = frozenset(
    {
        "draft",
        UNMERGEABLE,
        "changes_requested",
        "migrations",
        merge_word.UNCLEAR,
        merge_word.BLOCKED,
        merge_word.BEHIND,
        "release_reviews",
        "release_head",
        FORK,
        "merge_method",
    }
)
"""The other blockers with a reason of their own; every further one is `BLOCKED`. `merge_word.REVIEW` refuses no
approval (`refusal`)."""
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
    "SELECT r.head, r.number, g.person_id, e.checks FROM hub.release_request r CROSS JOIN LATERAL ("
    "SELECT k.id, k.person_id FROM (SELECT DISTINCT ON (u.fingerprint) u.id, u.person_id, u.at FROM ("
    "SELECT a.id, a.fingerprint, a.person_id, a.at FROM hub.release_approval a WHERE a.release_id = r.id UNION ALL"
    " SELECT n.id, n.fingerprint, n.person_id, n.at FROM hub.release_approval_again n WHERE n.release_id = r.id) u"
    " ORDER BY u.fingerprint, u.at DESC, u.id DESC) k ORDER BY k.at DESC, k.id DESC LIMIT %(keys)s) g"
    " LEFT JOIN hub.release_exception e ON e.approval_id = g.id AND e.head = r.head"
    " WHERE r.merge_request_id = %(id)s AND r.org_id = %(org)s AND r.state = 'ordered' AND r.merge_owner"
)
"""The ordered release of a merge request: the newest approval of each of its last `gate.REQUIRED` keys, also one given
again, with its own exception (the few approvals of one release by their indexes, the exception by its unique key)."""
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


def rank(check: Check) -> int:
    """The place of the check's state in the order of the lists, the worst first."""
    return _ORDER.index(check.state)


def _undone(check: Check) -> bool:
    return check.state not in ("skipped", "passed")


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


def _dropped(row: Sequence[Any], ignored: Mapping[str, Any], required: Collection[str]) -> bool:
    """A check run or check suite the build of the facts left out (`rules.IGNORED`): the merge leaves it out, so the
    page does too - a run only unless GitHub requires its name (`required`). One of a workflow the trusted lifecycle
    ignores goes whatever it says. Of a workflow the base deleted only a run goes that this row, kept apart from the
    facts, calls skipped as well; its suite stays, so a failure of it has a name."""
    if row[1] == "check_suite":
        return row[6] in ignored.get("suites", ())
    if row[1] != "check_run" or row[3] in required:
        return False
    skipped = rules.skipped({"status": row[4], "conclusion": row[5]})
    return row[6] in ignored.get("runs", ()) or (skipped and row[6] in ignored.get("skipped", ()))


_Newest = dict[tuple[str, str], dict[str | None, int]]


def _newest(rows: Iterable[Sequence[Any]]) -> _Newest:
    """The highest ID of the check runs by commit and name: of each workflow, and of all under None. A run that does not
    prove who posted it (`pulls.derive.apart`) is in neither, so it replaces no other one."""
    found: _Newest = {}
    for sha, kind, workflow, name, _status, _conclusion, ident in rows:
        if kind == "check_run" and not workflow.startswith(APART):
            by_workflow = found.setdefault((sha, name), {})
            for key in (workflow, None):
                by_workflow[key] = max(ident, by_workflow.get(key, ident))
    return found


def _counts(row: Sequence[Any], newest: _Newest, required: Collection[str]) -> bool:
    """A check run or status that is a result of its commit: not the hub's own status unless GitHub requires it
    (`required`), no placeholder, no canceller's skipped job and no run a newer one of its name on the same commit
    replaced (`pulls.derive`): of its workflow, or where one of the two names none. No run replaces one that does not
    prove who posted it (`pulls.derive.apart`)."""
    sha, kind, workflow, name, status, conclusion, ident = row
    if kind == "status":
        return name not in rules.HUB_STATUSES or name in required
    run = {"name": name, "status": status, "conclusion": conclusion}
    if kind != "check_run" or rules.documented_skip(run, frozenset()):
        return False
    if workflow.startswith(APART):
        return True
    known = newest[(sha, name)]
    others = (known[workflow], known.get("", ident)) if workflow else (known[None],)
    return bool(ident >= max(others))


def found_state(found: dict[str, Check], row: Sequence[Any]) -> str | None:
    """The state the check of a row of `CHECKS` has among the found ones; None for a row that is no result."""
    item = found.get(label(str(row[2]), str(row[3])))
    return None if item is None else item.state


def listed(
    rows: Sequence[Sequence[Any]], required: Collection[str] = (), ignored: Mapping[str, Any] | None = None
) -> tuple[Check, ...]:
    """The checks of the rows of `CHECKS`, one per name with its worst state, the worst first; `required`: the contexts
    GitHub requires; `ignored`: the checks the lifecycle ignores (`_dropped`)."""
    if ignored:
        rows = [row for row in rows if not _dropped(row, ignored, required)]
    newest = _newest(rows)
    found: dict[str, Check] = {}
    for row in rows:
        if _counts(row, newest, required):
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


def _ignored(facts: Mapping[str, Any]) -> dict[str, Any]:
    """The kept `rules.IGNORED` with its IDs as sets; empty when nothing of the head is left out."""
    kept = facts.get(rules.IGNORED)
    if not isinstance(kept, dict):
        return {}
    # older facts name no suites, and none name `skipped` where no such run was left out
    return {**kept, **{name: frozenset(kept.get(name, ())) for name in ("runs", "suites", "skipped")}}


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
    workflow still runs (`rules.LIFECYCLE_OPEN`), the release gate unless the facts say that it passed or that no gate
    is asked for (`none`, or `GATE_ASKED` false: an admin took the setting back, and what `gate` says is then the state
    of the checks a ruleset requires), and the contexts GitHub requires (`required`) - the last two on the head itself,
    where GitHub looks for them."""
    ran = [row for row in rows if row[1] in ("check_run", "status")]
    at_head = {str(row[3]) for row in ran if row[0] == head}
    policy = facts.get(KEY)
    asked = not isinstance(policy, dict) or policy.get(GATE_ASKED) is not False  # facts kept before the key: asked
    gates = (GATE_STATUS,) if asked and gate not in ("success", "none") else ()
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
    skipped check, so only a failed one explains it; `checks` counts a skipped one as a failure. It counts a red check
    of an ignored workflow, which the merge does not: where some are ignored, the word without them counts."""
    words = (facts.get("checks"), gate)
    red = _ignored(facts).get("red_checks", facts.get("red_checks"))
    return (
        _lifecycle(facts).get("read") is False
        or (red is True and "failed" not in states)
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
    repo = connection.execute(_REPO, (org, repo_now())).fetchone()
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
    required = () if known is None else known.required
    pinned = Pinned("", repo_now(), number, BRANCH, head, engine.VERSION, 0, origin=ORIGIN, person=True, org=str(org))
    inputs, _origin = engine.inputs_of((ORIGIN, *row[:15]), pinned, now)
    if inputs.facts is None or row[5] is not True:
        return Found(head, UNREAD, checks=listed(rows, required), fresh=False)
    found = assess(inputs)
    failing = engine.failing(found)
    kept = cast(dict[str, Any], row[4])
    gate = kept[KEY].get("release_gate") if isinstance(kept.get(KEY), dict) else None
    items = listed(rows, required, _ignored(kept))
    items = completed(items, rows, head, kept, gate=gate, required=required)
    state = _judged(items, kept, gate, failing)
    others = tuple(code for code in failing if code not in EXCEPTED and code != UNMERGEABLE)
    if inputs.facts.fork and FORK not in others:  # off the release path as a whole, so no rule of it names the fork
        others = (FORK, *others)
    merge: tuple[str, ...] = ()
    if UNMERGEABLE in failing:
        merge = merge_word.reasons(kept, others=others, checks=bool(needed(items, known)))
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
    lifts first - the head's own blockers, then the workgroup's constraints -, the checks last. The missing approving
    review is no reason: the approval gives it (module docstring)."""
    if found is None:
        return "not_open"
    if found.state == UNREAD:
        return "checks_unread"
    blockers = [code for code in found.blockers if code != merge_word.REVIEW]
    if blockers:
        return next((code for code in blockers if code in NAMED), BLOCKED)
    if found.workgroup not in (None, constraints.APPROVALS):
        return found.workgroup
    return None if found.state == GREEN else f"checks_{found.state}"


def shown(found: Found, limit: int) -> tuple[Check, ...]:
    """The checks of a list in short (`release.parts`), at most `limit`: first the ones that did not pass, then those an
    exception names, then the release gate and the ones GitHub requires on `main`, then the others, each group in the
    order of the list. It only shows: every decision of the hub is made over all of `checks`."""
    needs = {*(() if found.rules is None else found.rules.required), GATE_STATUS}
    named = set(found.names)

    def group(item: Check) -> int:
        if _undone(item):
            return 0
        return 1 if item.name in named else 2 if item.context in needs else 3

    return tuple(sorted(found.checks, key=group)[:limit])


def not_passed(items: Iterable[Check]) -> int:
    """How many checks failed, are missing or run; GitHub takes a skipped one as passed."""
    return sum(1 for item in items if _undone(item))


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
    """Every earlier approval of the open request must have excepted the checks this one does: one release, one
    exception. One that renews a refused request is not compared (`given` 0): its own exception counts (`_STORED`)."""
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
        # kept back inside the approval's held block, so the global audit lock comes after the order's row locks
        # (`agent_hub.release.approvals.approve`; follow-up of #4452, point 2 of the second analysis)
        hold(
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
    """The person and the excepted checks with their states of every approval that counts for the ordered release of
    `request` (`_STORED`), for exactly its head; none when one of them carries no exception."""
    named = {"keys": release_gate.REQUIRED, "id": request.id, "org": request.org}
    rows = connection.execute(_STORED, named).fetchall()
    if any((row[0], int(row[1])) != (request.head_sha, request.number) or row[3] is None for row in rows):
        return []
    return [(cast(UUID, row[2]), _states(row[3])) for row in rows]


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
    when nothing but excepted checks failed; one that fails on the missing review alone when that is left;
    `FACTS_PENDING` alone when the head's facts are not fresh right now, so the request waits for them; else the failed
    one with GitHub's true reasons (`_named`), and before them the reason why its exceptions no longer hold. Unchanged
    for every request but a release's, and where nothing but the workgroup's approvals are missing."""
    failed = tuple(assessment.blockers or assessment.reasons)
    release = request.origin == ORIGIN and governs(request.repo, request.base)
    excepting = LIFTABLE.issuperset(failed) and set(failed) != {constraints.APPROVALS}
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
    if not excepting or found.method is None:
        return refused
    held = constraints.hold_but_checks(connection, request, now, green=green)
    given = [] if green else _given(connection, request)
    if held not in {None, constraints.APPROVALS} or not (green or given):
        return refused
    void = None if green else _voided(connection, UUID(request.org), found, given)
    return _lifted(request, refused, found, void, held)


def _lifted(request: Pinned, assessment: Assessment, found: Found, void: str | None, held: str | None) -> Assessment:
    """The assessment without its checks (`excepted`), or the failed one with `void`, why the exceptions no longer
    hold, or with what else holds the merge: the approvals the workgroup misses (`held`) and the head's own blockers,
    of which the executor waits for the missing review."""
    if void is not None:
        return replace(assessment, blockers=(void, *(assessment.blockers or assessment.reasons)))
    left = found.blockers if held is None else (held, *found.blockers)
    if left:
        return replace(assessment, reasons=left[:1], blockers=left)
    return replace(assessment, passes=True, head_sha=request.head_sha, method=found.method, reasons=(), blockers=())
