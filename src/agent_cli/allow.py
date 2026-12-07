"""Pure done-gate logic for the session-store spine.

No Postgres, no network, no subprocess. Hooks and the CLI call evaluate_allow
with a snapshot of the current session.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Mapping

from .gate_order import latest_ordered_gate_rows
from .model_slots import (
    canonical_checklist,
    canonical_key,
    implementer_from_snapshot,
    models_from_snapshot,
    unrecorded_rows_hint,
)
from .pr_guard_config import one_review_for
from .small_change import VERDICT_SMALL, is_small_change_evidence
from . import object_ids

ACTIONS = ("claim-done", "pr-ready", "pr-create", "task-done")
# Ready may arrive before the last gate (draft CI); gate-blocked is not enough.
PR_READY_STATES = ("pushing", "pr-review")

CHECKLIST_KEYS: dict[str, tuple[str, ...]] = {
    "implement": (
        "session_registered",
        "spec_written",
        "implementer_done",
        "reviewer_approved",
        "local_check_pass",
        "pushed",
        "review_1_quality",
        "review_1_logic",
        "review_2_quality",
        "review_2_logic",
        "contributing_ok",
        "deviation_declared",
        "deviation_granted",
    ),
    "review": (
        "session_registered",
        "contributing_read",
        "contributing_ok",
        "coverage_ok",
        "handbook_ok",
        "review_1_quality",
        "review_1_logic",
        "review_2_quality",
        "review_2_logic",
        "deviation_declared",
        "deviation_granted",
    ),
    "resolve-conflicts": (
        "session_registered",
        "conflicts_resolved",
        "reviewer_approved",
        "local_check_pass",
        "pushed",
        "review_1_quality",
        "review_1_logic",
        "review_2_quality",
        "review_2_logic",
        "mergeable",
    ),
}

N_A_ALLOWED = frozenset(
    {
        "coverage_ok",
        "handbook_ok",
        "contributing_read",
        "contributing_ok",
        "deviation_declared",
        "deviation_granted",
    }
)

SECOND_REVIEW_KEYS = frozenset({"review_2_quality", "review_2_logic"})
SECOND_REVIEW_NOT_POSTED = "second review not posted"
EXTERNAL_SECOND_REVIEW_PREFIX = "external second review by "
_EXTERNAL_SECOND_REVIEW_HEAD = re.compile(rf"\bat ({object_ids.FULL})\b")
_FULL_SHA = object_ids.FULL_RE

# (stage, dimension, model slot). The provider comes from the device's
# ``models`` configuration (see model_slots).
GATE_PAIRS = (
    ("review-1", "quality", "first"),
    ("review-1", "logic", "first"),
    ("review-2", "quality", "second"),
    ("review-2", "logic", "second"),
)

GATE_UNAVAILABLE_KEYS = frozenset(
    {
        "review_1_quality",
        "review_1_logic",
        "review_2_quality",
        "review_2_logic",
    }
)

# Every `ja` needs --evidence (all keys of all workflows).
JA_EVIDENCE_REQUIRED: frozenset[str] = frozenset(
    key for keys in CHECKLIST_KEYS.values() for key in keys
)

TERMINAL_STATES: frozenset[str] = frozenset({"done", "failed", "merged", "superseded"})


@dataclass(frozen=True)
class AllowResult:
    allowed: bool
    action: str
    session: str | None
    task_id: str | None
    reason: str
    blocking: list[str]

    def to_json(self) -> dict[str, Any]:
        return {
            "allowed": self.allowed,
            "action": self.action,
            "session": self.session,
            "task_id": self.task_id,
            "reason": self.reason,
            "blocking": list(self.blocking),
        }


def requires_evidence(status: str, key: str) -> bool:
    """True when checklist set may only write this status with --evidence."""
    if status in ("n_a", "unavailable"):
        return True
    if status == "ja":
        return True
    return False


def second_review_na(key: str, evidence: str | None) -> bool:
    return (
        canonical_key(key) in SECOND_REVIEW_KEYS
        and evidence == SECOND_REVIEW_NOT_POSTED
    )


def both_second_reviews_na(statuses: Mapping[str, Any], evidence: Mapping[str, Any] | None) -> bool:
    """Both second-review keys are n_a with evidence exactly ``second review not posted``."""
    canonical_statuses = canonical_checklist(statuses)
    recorded = canonical_checklist(evidence) if isinstance(evidence, Mapping) else {}
    return all(
        canonical_statuses.get(key) == "n_a"
        and recorded.get(key) == SECOND_REVIEW_NOT_POSTED
        for key in SECOND_REVIEW_KEYS
    )


def external_second_review_ok(
    task: Mapping[str, Any],
    statuses: Mapping[str, Any],
    evidence: Mapping[str, Any] | None,
) -> bool:
    """External slot-second evidence replaces gate rows only for coordinator A38."""
    try:
        external = models_from_snapshot(task).second is None
    except (TypeError, ValueError):
        return False
    canonical_statuses = canonical_checklist(statuses)
    recorded = canonical_checklist(evidence) if isinstance(evidence, Mapping) else {}
    return external and all(
        canonical_statuses.get(key) == "ja"
        and external_second_review_evidence_ok(task, recorded.get(key))
        for key in SECOND_REVIEW_KEYS
    )


def external_second_review_evidence_ok(
    task: Mapping[str, Any], evidence: Any
) -> bool:
    """Require coordinator A38 provenance and the approved first-gate head."""
    payload = task.get("payload")
    coordinator = payload.get("coordinator") if isinstance(payload, Mapping) else None
    a38 = coordinator.get("a38") if isinstance(coordinator, Mapping) else None
    if not (a38 is True or isinstance(a38, Mapping) and a38.get("enabled") is True):
        return False
    if not isinstance(evidence, str) or not evidence.startswith(EXTERNAL_SECOND_REVIEW_PREFIX):
        return False
    match = _EXTERNAL_SECOND_REVIEW_HEAD.search(evidence)
    if match is None:
        return False
    evidence_head = match.group(1)
    try:
        first_vendor = models_from_snapshot(task).first
    except (TypeError, ValueError):
        return False
    latest = _latest_gates(list(task.get("gates") or []))
    for dimension in ("quality", "logic"):
        gate = latest.get(("review-1", dimension))
        if (
            gate is None
            or gate.get("vendor") != first_vendor
            or gate.get("verdict") != "approved"
            or gate.get("head_sha") != evidence_head
        ):
            return False
    second = a38.get("second_review") if isinstance(a38, Mapping) else None
    reviews = second.get("reviews") if isinstance(second, Mapping) else None
    return (
        isinstance(second, Mapping)
        and second.get("head") == evidence_head
        and second.get("status") == "posted"
        and isinstance(reviews, list)
        and bool(reviews)
        and not newest_reviews_block(reviews)
    )


def newest_reviews_block(reviews: list[Any]) -> bool:
    """True when the last posted review blocks. Intake never posts a review older
    than one already posted, so the last one is also the newest, as the guard reads it."""
    entries = [review for review in reviews if isinstance(review, dict)]
    return bool(entries) and entries[-1].get("blocks_merge") is True


def _tid(task: dict[str, Any]) -> str:
    return str(task.get("id", "?"))


def _latest_gates(gates: list[dict[str, Any]]) -> dict[tuple[str, str], dict[str, Any]]:
    return latest_ordered_gate_rows(gates)


def _latest_checks_by_name(checks: list[dict[str, Any]]) -> dict[str, str]:
    by_name: dict[str, str] = {}
    for c in checks:
        name = c.get("name")
        if not name:
            continue
        by_name[str(name)] = str(c.get("result") or "")
    return by_name


def ready_for_done_blocking(task: dict[str, Any]) -> list[str]:
    """Empty list = ready_for_done; else blocking entries "{tid}:{key}={status}"."""
    tid = _tid(task)
    workflow = task.get("workflow")
    required = CHECKLIST_KEYS.get(str(workflow) if workflow is not None else "")
    blocking: list[str] = []
    if not required:
        return [f"{tid}:workflow={workflow}"]

    checklist = canonical_checklist(task.get("checklist") or {})
    # Two reviews are required. Both second-review keys may be n_a only when their
    # evidence is exactly "second review not posted" and this opener is listed
    # in one_review_authors on the trusted default-branch file. A missing
    # file, a missing key, an empty list, or any other evidence keeps both
    # gates. An entry that exists only on the pull request head does not count.
    trusted = task.get("trusted_pr_guard")
    opener = task.get("pull_opener")
    recorded = task.get("checklist_evidence")
    external_second = external_second_review_ok(
        task,
        checklist,
        recorded if isinstance(recorded, Mapping) else None,
    )
    skip_second_gates = both_second_reviews_na(
        checklist,
        recorded if isinstance(recorded, Mapping) else None,
    ) and one_review_for(
        trusted if isinstance(trusted, Mapping) else None,
        opener if isinstance(opener, str) else "",
    )
    for key in required:
        st = checklist.get(key)
        if st is None:
            blocking.append(f"{tid}:{key}=missing")
            continue
        if st == "ja":
            continue
        if st == "n_a" and key in N_A_ALLOWED:
            continue
        if st == "n_a" and skip_second_gates and key in SECOND_REVIEW_KEYS:
            continue
        blocking.append(f"{tid}:{key}={st}")

    summaries = task.get("summaries") or {}
    en = str(summaries.get("en") or "").strip()
    de = str(summaries.get("de") or "").strip()
    if not en or not de:
        blocking.append(f"{tid}:summary=missing")

    if checklist.get("deviation_declared") == "ja" and checklist.get("deviation_granted") != "ja":
        blocking.append(
            f"{tid}:deviation_granted={checklist.get('deviation_granted', 'missing')}"
        )

    by_name = _latest_checks_by_name(list(task.get("local_checks") or []))
    for name, result in by_name.items():
        if result == "fail":
            blocking.append(f"{tid}:local_check:{name}=fail")
    if checklist.get("local_check_pass") == "ja":
        ok = [r for r in by_name.values() if r in ("pass", "skip")]
        if not ok:
            blocking.append(f"{tid}:local_check_pass=ja_without_pass_skip")

    latest = _latest_gates(list(task.get("gates") or []))
    # Recorded-state read: done checks validate gate and agent rows that already exist.
    models = models_from_snapshot(task)
    # Validate the task's implementation selection through the same resolver
    # used by start and the chain, even though done gates below concern reviews.
    implementer_from_snapshot(task)
    heads: set[str] = set()
    all_gates_ok = True
    for stage, dim, slot in GATE_PAIRS:
        vendor = models.for_slot(slot)
        if slot == "second" and external_second:
            continue
        if skip_second_gates and stage == "review-2":
            continue
        if vendor is None:
            blocking.append(f"{tid}:gate:{stage}/{dim}=external_review_missing")
            all_gates_ok = False
            continue
        got = latest.get((stage, dim))
        if got is None:
            blocking.append(f"{tid}:gate:{stage}/{dim}=missing")
            all_gates_ok = False
            continue
        got_vendor = got.get("vendor")
        verdict = got.get("verdict")
        head = str(got.get("head_sha") or "")
        if got_vendor != vendor or verdict != "approved":
            blocking.append(f"{tid}:gate:{stage}/{dim}={got_vendor}/{verdict}")
            all_gates_ok = False
        if not head:
            blocking.append(f"{tid}:gate:{stage}/{dim}=no_head")
            all_gates_ok = False
        else:
            heads.add(head)
    if all_gates_ok and len(heads) != 1:
        blocking.append(f"{tid}:gate:head_sha=mismatch")

    if str(workflow) == "implement":
        # Coordinator snapshots carry no small_change: the small route is spine-only.
        recorded_evidence = recorded if isinstance(recorded, Mapping) else {}
        if any(
            is_small_change_evidence(recorded_evidence.get(key))
            for key in ("implementer_done", "reviewer_approved")
        ):
            small = task.get("small_change")
            if not isinstance(small, dict):
                blocking.append(f"{tid}:small_change=missing")
            elif small.get("verdict") != VERDICT_SMALL:
                blocking.append(f"{tid}:small_change=not-small")
            elif all_gates_ok and len(heads) == 1:
                gate_head = next(iter(heads))
                if not _FULL_SHA.fullmatch(gate_head):
                    blocking.append(f"{tid}:small_change=gate_head_not_full_sha")
                elif small.get("head") != gate_head:
                    blocking.append(f"{tid}:small_change=head_mismatch")
            # The measured base is proven only against the merged pull request, so the
            # small route reaches done through close-from-pr alone.
            if task.get("small_change_base_verified") is not True:
                blocking.append(f"{tid}:small_change=base_unverified")

    return blocking


def _filter_session(
    session_id: str | None, session_tasks: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    if session_id is None:
        return list(session_tasks)
    sid = str(session_id)
    return [t for t in session_tasks if str(t.get("session_id")) == sid]


def _open_tasks(tasks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [t for t in tasks if str(t.get("state")) not in TERMINAL_STATES]


def stored_names_hint(tasks: list[dict[str, Any]]) -> str:
    """The ``recorded_slots`` hint when a task holds names of an earlier version.

    Without ``recorded_slots`` such gate stages and checklist keys read as
    absent, so the refusal names the missing configuration.
    """
    names: list[object] = []
    for task in tasks:
        checklist = task.get("checklist")
        if isinstance(checklist, Mapping):
            names.extend(checklist)
        names.extend(
            gate.get("stage")
            for gate in task.get("gates") or []
            if isinstance(gate, Mapping)
        )
    return unrecorded_rows_hint(names)


def evaluate_allow(
    action: str,
    *,
    session_id: str | None,
    task_id: str | None,
    session_tasks: list[dict[str, Any]],
    create_has_draft: bool = False,
) -> AllowResult:
    """Decide allow/deny from the passed session tasks only."""
    if action not in ACTIONS:
        return AllowResult(
            allowed=False,
            action=action,
            session=session_id,
            task_id=task_id,
            reason=f"unknown action, expected: {','.join(ACTIONS)}",
            blocking=[],
        )

    tasks = _filter_session(session_id, session_tasks)
    open_tasks = _open_tasks(tasks)

    if action == "claim-done":
        # No session / no open tasks: nothing to block.
        if not open_tasks:
            return AllowResult(
                allowed=True,
                action=action,
                session=session_id,
                task_id=task_id,
                reason="allow",
                blocking=[],
            )
        blocking: list[str] = []
        for t in open_tasks:
            blocking.extend(ready_for_done_blocking(t))
        if blocking:
            return AllowResult(
                allowed=False,
                action=action,
                session=session_id,
                task_id=task_id,
                reason="open tasks are not ready_for_done"
                + stored_names_hint(open_tasks),
                blocking=blocking,
            )
        return AllowResult(
            allowed=True,
            action=action,
            session=session_id,
            task_id=task_id,
            reason="allow",
            blocking=[],
        )

    if action == "pr-ready":
        if not open_tasks:
            return AllowResult(
                allowed=False,
                action=action,
                session=session_id,
                task_id=task_id,
                reason="no open task in this session — run agent task first",
                blocking=[],
            )
        if any(str(t.get("state")) in PR_READY_STATES for t in open_tasks):
            return AllowResult(
                allowed=True,
                action=action,
                session=session_id,
                task_id=task_id,
                reason="allow",
                blocking=[],
            )
        states = sorted({str(t.get("state")) for t in open_tasks})
        return AllowResult(
            allowed=False,
            action=action,
            session=session_id,
            task_id=task_id,
            reason=f"no task in pushing/pr-review (states: {','.join(states)})",
            blocking=[f"{_tid(t)}:state={t.get('state')}" for t in open_tasks],
        )

    if action == "pr-create":
        if create_has_draft:
            return AllowResult(
                allowed=True,
                action=action,
                session=session_id,
                task_id=task_id,
                reason="allow",
                blocking=[],
            )
        return AllowResult(
            allowed=False,
            action=action,
            session=session_id,
            task_id=task_id,
            reason="gh pr create requires --draft",
            blocking=[],
        )

    # task-done
    if not task_id:
        return AllowResult(
            allowed=False,
            action=action,
            session=session_id,
            task_id=task_id,
            reason="task-done requires --task",
            blocking=[],
        )
    # Session set: only that session's tasks; else the full list.
    pool = tasks if session_id is not None else list(session_tasks)
    match = [t for t in pool if str(t.get("id")) == str(task_id)]
    if not match:
        return AllowResult(
            allowed=False,
            action=action,
            session=session_id,
            task_id=task_id,
            reason=f"task {task_id} not found in this session",
            blocking=[],
        )
    blocking = ready_for_done_blocking(match[0])
    if blocking:
        return AllowResult(
            allowed=False,
            action=action,
            session=session_id,
            task_id=task_id,
            reason="task is not ready_for_done" + stored_names_hint(match[:1]),
            blocking=blocking,
        )
    return AllowResult(
        allowed=True,
        action=action,
        session=session_id,
        task_id=task_id,
        reason="allow",
        blocking=[],
    )
