"""U-HUB-outbox (FLEET-ASSIGNMENT): the `assignment` of a work VM sample is kept per work VM and session in
`hub.workvm_assignment`, the newest one only; a foreign or unknown work VM records nothing, an older runner's sample
without it records nothing, and a malformed or misplaced assignment refuses the item."""

from __future__ import annotations

from typing import Any

from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.outbox.support import NOT_CONTRACT, Outbox, item, sample

WVM = "wvm-0a1b2c3d"
CI_VM = "wvm-0a1b2c3e"
SHA = "a" * 40
ROWS = (
    "SELECT vm_id, session_id::text, device_id::text, role, image, executing, check_id, check_name, head_sha"
    " FROM hub.workvm_assignment ORDER BY vm_id, session_id"
)


def check(**extra: Any) -> dict[str, Any]:
    return {"check_id": "ck-0123456789ab", "check": "light", **extra}


def test_the_newest_assignment_of_each_work_vm_is_kept(outbox: Outbox) -> None:
    _task, session = outbox.session()
    samples = [
        sample("workvm", WVM, outbox.now(-30), session_id=session, assignment={"role": "task", "executing": False}),
        sample(
            "workvm",
            WVM,
            outbox.now(-15),
            session_id=session,
            assignment={"role": "task", "executing": True, "image": "work-2026.12.20"},
        ),
        sample(
            "workvm",
            CI_VM,
            outbox.now(-15),
            session_id=session,
            assignment={"role": "ci", "executing": True, "ci": check(sha=SHA)},
        ),
        # an older runner: no assignment, nothing recorded
        sample("workvm", "wvm-0a1b2c3f", outbox.now(-15), session_id=session),
    ]
    assert outbox.statuses(item(1, "metrics", {"samples": samples})) == [(1, "ok", None)]
    device = outbox.device.id
    assert outbox.desk.rows(ROWS) == [
        (WVM, session, device, "task", "work-2026.12.20", True, None, None, None),
        (CI_VM, session, device, "ci", None, True, "ck-0123456789ab", "light", SHA),
    ]
    # a replayed older sample changes nothing; a newer one replaces the row (the check ended)
    older = samples[0]
    newer = sample("workvm", CI_VM, outbox.now(), session_id=session, assignment={"role": "ci", "executing": False})
    assert outbox.statuses(item(2, "metrics", {"samples": [older, newer]})) == [(2, "ok", None)]
    assert outbox.desk.rows(ROWS) == [
        (WVM, session, device, "task", "work-2026.12.20", True, None, None, None),
        (CI_VM, session, device, "ci", None, False, None, None, None),
    ]


def test_within_one_item_the_newest_sample_names_the_assignment_whatever_their_order(outbox: Outbox) -> None:
    """Two samples of one work VM in one item, the newer one first: the older one that follows does not replace it
    (`handlers_metrics.assignments` keeps the newest per work VM and session before the upsert)."""
    _task, session = outbox.session()
    newer = sample("workvm", WVM, outbox.now(), session_id=session, assignment={"role": "run", "executing": True})
    older = sample("workvm", WVM, outbox.now(-15), session_id=session, assignment={"role": "task", "executing": False})
    assert outbox.statuses(item(1, "metrics", {"samples": [newer, older]})) == [(1, "ok", None)]
    assert outbox.desk.rows(ROWS) == [(WVM, session, outbox.device.id, "run", None, True, None, None, None)]


def test_a_changed_assignment_keeps_the_old_one_in_the_history(outbox: Outbox) -> None:
    """E-66: the trigger keeps the old values of what the VM carries; a newer sample with the same assignment keeps
    nothing."""
    _task, session = outbox.session()
    given = {"role": "run", "executing": True}
    first = sample("workvm", WVM, outbox.now(-30), session_id=session, assignment=given)
    same = sample("workvm", WVM, outbox.now(-15), session_id=session, assignment=given)
    ended = sample("workvm", WVM, outbox.now(), session_id=session, assignment={**given, "executing": False})
    for seq, found in enumerate((first, same, ended), 1):
        assert outbox.statuses(item(seq, "metrics", {"samples": [found]})) == [(seq, "ok", None)]
    kept = outbox.desk.rows(
        "SELECT old_values ->> 'executing' FROM hub.row_history WHERE table_name = 'workvm_assignment'"
    )
    assert kept == [("true",)]


def test_an_assignment_of_a_foreign_vm_records_nothing(outbox: Outbox) -> None:
    """The assignment counts only after the checks of the sample: a work VM another session holds, or an unknown
    session, records nothing (no fabricated assignment across sessions or tenants)."""
    _task, mine = outbox.session()
    _task, second = outbox.session()
    first = sample("workvm", WVM, outbox.now(), session_id=mine)
    assert outbox.statuses(item(1, "metrics", {"samples": [first]})) == [(1, "ok", None)]
    taken = sample("workvm", WVM, outbox.now(1), session_id=second, assignment={"role": "ci", "executing": True})
    assert outbox.statuses(item(2, "metrics", {"samples": [taken]})) == [(2, "ok", None)]
    assert outbox.desk.rows("SELECT count(*) FROM hub.workvm_assignment") == [(0,)]
    unknown = sample(
        "workvm", "wvm-00000002", outbox.now(), session_id=new_id(), assignment={"role": "task", "executing": True}
    )
    assert outbox.statuses(item(3, "metrics", {"samples": [unknown]})) == [(3, "rejected", "not_found")]
    assert outbox.desk.rows("SELECT count(*) FROM hub.workvm_assignment") == [(0,)]


def test_only_a_work_vm_sample_names_a_well_formed_assignment(outbox: Outbox) -> None:
    _task, session = outbox.session()
    ts = outbox.now()
    task = {"role": "task", "executing": True}
    cases = [
        sample("device", outbox.device.id, ts, assignment=task),
        sample("session", session, ts, assignment=task),
        sample("workvm", WVM, ts, session_id=session, assignment={"role": "other", "executing": True}),
        sample("workvm", WVM, ts, session_id=session, assignment={"role": "task"}),
        sample("workvm", WVM, ts, session_id=session, assignment={**task, "ci": check()}),  # a check on no CI VM
        sample(
            "workvm", WVM, ts, session_id=session, assignment={"role": "ci", "executing": True, "ci": check(sha="x")}
        ),
        sample("workvm", WVM, ts, session_id=session, assignment={**task, "image": "-bad image"}),
        sample("workvm", WVM, ts, session_id=session, assignment={**task, "repo": "dfxswiss/agent"}),
    ]
    for seq, bad in enumerate(cases, 1):
        response = outbox.push(item(seq, "metrics", {"samples": [bad]}), extensions=NOT_CONTRACT)
        assert response.json()["results"] == [{"origin_seq": seq, "status": "rejected", "error": "request_invalid"}]
    assert outbox.desk.rows("SELECT count(*) FROM hub.workvm_assignment") == [(0,)]
