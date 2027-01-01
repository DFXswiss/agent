"""U-HUB-scheduler (health): rule E-78 point 6 - when work fails to start on a device, the platform's next attempt goes
to another device, and a device whose starts keep failing takes no new work while another device can
(`agent_hub.scheduler.health`, `agent_hub.scheduler.core.choose(avoid=...)`, `judge` reason `failing(<n>)`)."""

from __future__ import annotations

import ast
import json
import logging
from pathlib import Path
from uuid import UUID

import pytest

from agent_hub.capacity import room
from agent_hub.failover import watchdog
from agent_hub.scheduler import health
from agent_hub.scheduler.core import NoPlacement, Placement, choose
from agent_hub.scheduler.reschedule import reschedule
from agent_hub.sessions import recovery
from agent_hub.storage import textfile
from agent_hub.storage.sizes import Sizes
from agent_hub.storage.textfile import render
from tests.platform.hub.device.support import org_device_scene
from tests.platform.hub.failover.test_sweep import operation
from tests.platform.hub.orgs.support import Actor, World, new_id
from tests.platform.hub.scheduler.test_core import CROWDED, NOW, ROOT, A, B, C, dev
from tests.platform.hub.tasks.support import CAPACITY, Desk

FULL = {**CAPACITY, "memory_measured_free_mib": 0, "memory_free_mib": 0}
"""A device without free RAM."""
"""A device that reports no room for a new VM."""

# --- the decision (pure) ---


def test_the_attempt_after_a_failed_start_goes_to_another_device() -> None:
    """A has the lower score and would be chosen; the attempt avoids it and takes B."""
    found = choose([dev(A, load=10), dev(B, load=60)], now=NOW, avoid=A)
    assert isinstance(found, Placement)
    assert found.device_id == B
    assert found.detail.endswith(f" avoided={A}")


def test_a_chosen_device_whose_start_failed_is_avoided() -> None:
    """Rule E-78 point 6, work placed by hand too: the operator's chosen device the start failed on is no preference
    for the attempt - another eligible device takes it, and the chosen device only when no other can. A chosen device
    that is not the avoided one keeps its preference; when it is not eligible, `avoid` applies as for any attempt."""
    found = choose([dev(A, load=10), dev(B, load=60)], now=NOW, preferred=A, avoid=A)
    assert isinstance(found, Placement)
    assert found.device_id == B
    assert found.detail.endswith(f" avoided={A}")
    assert f"preferred={A}:avoided" in found.detail
    only = choose([dev(A, load=10), dev(B, load=60, online=False)], now=NOW, preferred=A, avoid=A)
    assert isinstance(only, Placement)
    assert only.device_id == A
    kept = choose([dev(A, load=60), dev(B, load=10)], now=NOW, preferred=A, avoid=B)
    assert isinstance(kept, Placement)
    assert kept.device_id == A
    gone = choose([dev(A, load=10, online=False), dev(B, load=60), dev(C, load=30)], now=NOW, preferred=A, avoid=C)
    assert isinstance(gone, Placement)
    assert gone.device_id == B
    assert gone.detail.endswith(f" avoided={C}")
    assert f"preferred={A}:offline" in gone.detail


def test_the_avoided_device_is_taken_when_no_other_device_can() -> None:
    """Better the same device again than no start: B is full, so A takes the attempt (no `avoided=` note)."""
    found = choose([dev(A, load=10), dev(B, load=60, host_free=0)], now=NOW, avoid=A)
    assert isinstance(found, Placement)
    assert found.device_id == A
    assert "avoided=" not in found.detail


def test_avoiding_a_device_that_is_not_the_choice_changes_nothing() -> None:
    plain = choose([dev(A, load=10), dev(B, load=60)], now=NOW)
    avoided = choose([dev(A, load=10), dev(B, load=60)], now=NOW, avoid=C)
    assert isinstance(plain, Placement)
    assert isinstance(avoided, Placement)
    assert (avoided.device_id, avoided.detail) == (plain.device_id, plain.detail)


def test_avoiding_a_device_never_makes_a_failing_one_eligible() -> None:
    """The whole judgment first: B keeps failing, so A - the avoided device - is the only eligible one and takes the
    attempt again; B stays named `failing(5)`."""
    found = choose([dev(A, load=10, start_failures=1), dev(B, load=60, start_failures=5)], now=NOW, avoid=A)
    assert isinstance(found, Placement)
    assert found.device_id == A
    assert "avoided=" not in found.detail
    assert f"{B}:failing(5)" in found.detail


def test_avoiding_a_device_never_makes_a_strained_one_eligible() -> None:
    """VMs wait for RAM on B (strained `queue`), whose VM has no room, while A has some: A takes the attempt again."""
    found = choose([dev(A, load=10), dev(B, load=5, vms=CROWDED, host_free=60000, queued=1024)], now=NOW, avoid=A)
    assert isinstance(found, Placement)
    assert found.device_id == A
    assert "avoided=" not in found.detail
    assert f"{B}:strained(" in found.detail


def test_the_avoided_device_is_left_out_of_the_order_only() -> None:
    """Three eligible devices: the avoided one with the lowest score is left out, the others keep their order."""
    found = choose([dev(A, load=10), dev(B, load=40), dev(C, load=30)], now=NOW, avoid=A)
    assert isinstance(found, Placement)
    assert found.device_id == C
    assert f"candidates={C}:30,{B}:40 " in found.detail


def test_the_targets_of_moves_and_children_skip_a_failing_device_too() -> None:
    """`capacity.room.eligible` judges without point 7 but with point 8."""
    found = room.eligible([dev(A, load=10, start_failures=health.FAILING_THRESHOLD), dev(B, load=60)], NOW)
    assert [item.device_id for item, _fit in found] == [B]


def test_a_failing_device_takes_no_new_work_while_another_can() -> None:
    """A has the lower score but `FAILING_THRESHOLD` start failures in the window: B gets the session, and the log
    names why A was left out."""
    found = choose(
        [dev(A, load=10, start_failures=health.FAILING_THRESHOLD), dev(B, load=60)],
        now=NOW,
    )
    assert isinstance(found, Placement)
    assert found.device_id == B
    assert f"failing({health.FAILING_THRESHOLD})" in found.detail


def test_a_device_below_the_threshold_still_takes_work() -> None:
    found = choose(
        [dev(A, load=10, start_failures=health.FAILING_THRESHOLD - 1), dev(B, load=60)],
        now=NOW,
    )
    assert isinstance(found, Placement)
    assert found.device_id == A
    assert "failing" not in found.detail


def test_a_failing_device_is_still_used_when_it_is_the_only_one() -> None:
    """No start at all would be worse: with every eligible device failing, the order of ADR-819 decides as before."""
    found = choose(
        [dev(A, load=10, start_failures=5), dev(B, load=60, start_failures=health.FAILING_THRESHOLD)],
        now=NOW,
    )
    assert isinstance(found, Placement)
    assert found.device_id == A


def test_a_failing_device_does_not_hide_why_nothing_fits() -> None:
    """When the only other device is full, the failing one stays a candidate; nothing changes for the waiting
    reasons."""
    found = choose([dev(A, host_free=0, start_failures=5)], now=NOW)
    assert isinstance(found, NoPlacement)


# --- the textfile ---


def test_the_textfile_names_the_start_failures_per_device() -> None:
    body = render(Sizes(database=1, tables=()), 1, 0.0, start_failures={B: 3, A: 1})
    lines = body.splitlines()
    assert "# TYPE agent_hub_device_start_failures gauge" in lines
    found = [line for line in lines if line.startswith("agent_hub_device_start_failures{")]
    assert found == [
        f'agent_hub_device_start_failures{{device="{A}"}} 1',
        f'agent_hub_device_start_failures{{device="{B}"}} 3',
    ]


def test_the_textfile_without_start_failures_has_no_series() -> None:
    body = render(Sizes(database=1, tables=()), 1, 0.0)
    assert not [line for line in body.splitlines() if line.startswith("agent_hub_device_start_failures{")]


# --- the counts from the rows (hub database) ---


def place(desk: Desk) -> int:
    return reschedule(desk.hub.app.state.hub, [UUID(desk.wg)])


def counts(desk: Desk) -> dict[str, int]:
    with desk.hub.pool.connection() as connection:
        return health.failures(connection, desk.hub.clock())


def other(desk: Desk, device_id: str) -> Actor:
    return desk.scene.other_device if device_id == desk.scene.device.id else desk.scene.device


def failed_start(desk: Desk, reason: str = "agent_start_failed") -> tuple[str, str, str]:
    """A new task whose main session fails to start with `reason`; its task, session and device."""
    task, session = desk.started()
    device = str(desk.session(session)["device_id"])
    desk.walk(session, "vm_assigning", "vm_ready", "sandbox_ready", "agent_starting", device=device_actor(desk, device))
    desk.transition(session, "failed", reason, device=device_actor(desk, device))
    return task, session, device


def device_actor(desk: Desk, device_id: str) -> Actor:
    return desk.scene.device if device_id == desk.scene.device.id else desk.scene.other_device


def attempt_of(desk: Desk, session: str) -> str:
    [(found,)] = desk.rows("SELECT id::text FROM hub.session WHERE recovery_of = %s", session)
    return str(found)


@pytest.fixture
def two(world: World) -> Desk:
    desk = Desk(org_device_scene(world))
    desk.online(desk.scene.device)
    desk.online(desk.scene.other_device)
    return desk


def test_the_recovery_after_a_failed_start_is_placed_on_the_other_device(
    two: Desk, caplog: pytest.LogCaptureFixture
) -> None:
    """Both devices report the same score, so the smaller ID would take the attempt again (ADR-819 section 4); the
    attempt avoids the device its session failed to start on, and the placement log says so."""
    _task, first, device = failed_start(two)
    attempt = attempt_of(two, first)
    with two.hub.pool.connection() as connection:
        assert health.avoided(connection, attempt) == device
        assert health.avoided(connection, first) is None
    two.hub.clock.advance(recovery.BACKOFF_SECONDS[0] + 1)
    two.online(two.scene.device)
    two.online(two.scene.other_device)
    caplog.set_level(logging.INFO)
    assert place(two) == 1
    assert str(two.session(attempt)["device_id"]) == other(two, device).id
    [line] = [
        record.getMessage() for record in caplog.records if f"scheduler.placed session={attempt}" in record.getMessage()
    ]
    assert f"avoided={device}" in line


def test_the_recovery_comes_back_to_the_device_when_it_is_the_only_one(two: Desk) -> None:
    _task, first, device = failed_start(two)
    attempt = attempt_of(two, first)
    two.hub.clock.advance(recovery.BACKOFF_SECONDS[0] + 1)
    two.online(device_actor(two, device))
    two.online(other(two, device), FULL)
    assert place(two) == 1
    assert str(two.session(attempt)["device_id"]) == device


def test_only_starts_that_failed_count(two: Desk) -> None:
    """A start cause counts; a session that worked and then lost its guest does not, nor a stop by a person."""
    _task, _first, device = failed_start(two, "sandbox_failed")
    assert counts(two) == {device: 1}
    _task, session = two.started()
    on = str(two.session(session)["device_id"])
    two.walk(session, "vm_assigning", "prompt_delivering", "working", device=device_actor(two, on))
    two.transition(session, "failed", "guest_unreachable", device=device_actor(two, on))
    assert counts(two) == {device: 1}
    # and its recovery attempt keeps the order of ADR-819: the device lost the VM of a running session, it did not
    # fail to start one
    with two.hub.pool.connection() as connection:
        assert health.avoided(connection, attempt_of(two, session)) is None
    # a cause that is no start failure (the device went away before the agent came up) neither counts nor is avoided
    _task, offline, _device = failed_start(two, "device_offline")
    assert counts(two) == {device: 1}
    with two.hub.pool.connection() as connection:
        assert health.avoided(connection, attempt_of(two, offline)) is None


def failed_request(desk: Desk, task: str, session: str, code: str = health.WORKVM_START_FAILED) -> str:
    found = operation(desk, task, session, "workvm.request", "failed")
    desk.execute(
        "UPDATE hub.operation SET error_code = %s, finished_at = %s WHERE id = %s", code, desk.hub.clock(), found
    )
    return found


RUNNER_WORKVM = ROOT / "src" / "agent_runner" / "workvm" / "manager.py"


def test_the_counted_code_is_what_the_runner_answers_for_a_failed_work_vm_start() -> None:
    """Tied to the runner's code (`agent_runner.workvm.manager`, read as a syntax tree): in every function that counts
    a failed start (`self.start_times.failures += 1`), the operation answers raised after the count are
    `health.WORKVM_START_FAILED` - in the clone and boot of a new VM and in the resume of a stopped one - and the
    warm pool, which counts its own failed starts, answers no operation. Two exceptions answer `workvm_unavailable`, a
    state of the device's setup the hub does not count (module docstring of `agent_hub.scheduler.health`): the resume
    (`_start_stopped`), when its failed start is followed by the volume of the slot homes being away, or by an instance
    that cannot be confirmed gone, and it keeps the VM stopped with its disk; and the boot of a new VM (`_boot`), when
    the network boundary does not hold. Any other path that answers `workvm_unavailable` after a counted failure fails
    this test."""
    tree = ast.parse(RUNNER_WORKVM.read_text(encoding="utf-8"))
    found: dict[str, set[str]] = {}
    for function in ast.walk(tree):
        if not isinstance(function, ast.FunctionDef | ast.AsyncFunctionDef):
            continue
        counts_at = [
            node.lineno
            for node in ast.walk(function)
            if isinstance(node, ast.AugAssign)
            and isinstance(node.target, ast.Attribute)
            and node.target.attr == "failures"
            and ast.unparse(node.target) == "self.start_times.failures"
        ]
        if not counts_at:
            continue
        found[function.name] = {
            str(node.exc.args[0].value)
            for node in ast.walk(function)
            if isinstance(node, ast.Raise)
            and isinstance(node.exc, ast.Call)
            and ast.unparse(node.exc.func) == "OperationFailed"
            and node.exc.args
            and isinstance(node.exc.args[0], ast.Constant)
            and node.lineno > min(counts_at)
        }
    answering = {name: codes for name, codes in found.items() if codes}
    assert len(answering) >= 2, found
    assert len(found) > len(answering), found  # the warm pool counts and answers nothing
    setup = {"_start_stopped", "_boot"}
    for name, codes in answering.items():
        allowed = {health.WORKVM_START_FAILED} | ({"workvm_unavailable"} if name in setup else set())
        assert health.WORKVM_START_FAILED in codes, (name, codes)
        assert codes <= allowed, (name, codes)
    assert health.WORKVM_START_FAILED != "workvm_unavailable"


RUNNER_PIPELINE = ROOT / "src" / "agent_runner" / "operations" / "pipeline.py"
RUNNER_ERRORS = ROOT / "src" / "agent_runner" / "workvm" / "jobs.py"
RUNNER_FAILURES = ROOT / "src" / "agent_runner" / "operations" / "failures.py"
"""Where `known_code` lives (moved out of `operations/extensions.py`, which still names it for the pipeline)."""


def _raised_codes(function: ast.AST, name: str) -> set[str]:
    return {
        str(node.exc.args[0].value)
        for node in ast.walk(function)
        if isinstance(node, ast.Raise)
        and isinstance(node.exc, ast.Call)
        and ast.unparse(node.exc.func) == name
        and node.exc.args
        and isinstance(node.exc.args[0], ast.Constant)
    }


def test_an_unexpected_error_of_the_work_vm_executor_counts_too() -> None:
    """The decision pinned to the runner's code: the operation pipeline answers every executor exception that is no
    `OperationFailed` with `health.WORKVM_START_FAILED`, and the work VM manager's `ensure_running` raises such an
    exception (`WorkVmError("workvm_gone")`) when the scope's VM is starting or being deleted. Such a request counts
    as a start failure of the device on purpose (module docstring of `agent_hub.scheduler.health`); a runner that
    answers it with a code of its own makes this test fail, and the decision is taken again."""
    pipeline = ast.parse(RUNNER_PIPELINE.read_text(encoding="utf-8"))
    generic = [
        handler
        for handler in ast.walk(pipeline)
        if isinstance(handler, ast.ExceptHandler)
        and handler.type is not None
        and ast.unparse(handler.type) == "Exception"
        and any(
            isinstance(node, ast.Call)
            and ast.unparse(node.func) == "OperationFailed"
            and node.args
            and isinstance(node.args[0], ast.Constant)
            and node.args[0].value == health.WORKVM_START_FAILED
            for node in ast.walk(handler)
        )
    ]
    assert generic, "the pipeline no longer answers an unexpected executor error with the counted code"
    manager = ast.parse(RUNNER_WORKVM.read_text(encoding="utf-8"))
    [ensure] = [
        node
        for node in ast.walk(manager)
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef) and node.name == "ensure_running"
    ]
    assert _raised_codes(ensure, "WorkVmError") == {"workvm_gone"}
    assert _raised_codes(ensure, "OperationFailed") == set()
    errors = ast.parse(RUNNER_ERRORS.read_text(encoding="utf-8"))
    [error_class] = [node for node in ast.walk(errors) if isinstance(node, ast.ClassDef) and node.name == "WorkVmError"]
    assert "OperationFailed" not in {ast.unparse(base) for base in error_class.bases}


def test_a_code_outside_the_closed_list_counts_too() -> None:
    """The third source of the counted code, pinned to the runner's code: the pipeline answers a failed operation
    with `known_code(failure.code)`, whose fallback for a code outside the closed list
    (`contracts/enums/operation-error-codes.json`) is `health.WORKVM_START_FAILED`, and `unavailable` - the code the
    work VM manager raises when a declared command's workspace cannot be read - is outside that list. Such a request
    counts as a start failure of the device on purpose (module docstring of `agent_hub.scheduler.health`)."""
    failures = ast.parse(RUNNER_FAILURES.read_text(encoding="utf-8"))
    [known] = [node for node in ast.walk(failures) if isinstance(node, ast.FunctionDef) and node.name == "known_code"]
    [fallback] = [arg for arg in known.args.args if arg.arg == "fallback"]
    defaults = dict(
        zip([arg.arg for arg in known.args.args][-len(known.args.defaults) :], known.args.defaults, strict=True)
    )
    assert fallback.arg in defaults
    default = defaults["fallback"]
    assert isinstance(default, ast.Constant)
    assert default.value == health.WORKVM_START_FAILED
    pipeline = ast.parse(RUNNER_PIPELINE.read_text(encoding="utf-8"))
    calls = [
        node
        for node in ast.walk(pipeline)
        if isinstance(node, ast.Call)
        and ast.unparse(node.func) == "known_code"
        and [ast.unparse(arg) for arg in node.args] == ["failure.code"]
    ]
    assert calls, "the pipeline no longer maps the code of a failed operation with known_code"
    assert all(len(call.args) == 1 and not call.keywords for call in calls)
    codes = json.loads((ROOT / "contracts" / "enums" / "operation-error-codes.json").read_text(encoding="utf-8"))
    listed = {entry if isinstance(entry, str) else entry["code"] for entry in codes["codes"]}
    assert health.WORKVM_START_FAILED in listed
    assert "unavailable" not in listed
    manager = RUNNER_WORKVM.read_text(encoding="utf-8")
    assert "OperationFailed(failed.error" in manager
    assert '"unavailable"' in manager


def test_the_written_textfile_carries_the_counts_of_the_rows(two: Desk, tmp_path: Path) -> None:
    """`textfile.write`, the only producer of the series in production, reads the counts from the rows: a failed
    start gives the device its line, and a removed device has none."""
    _task, _first, device = failed_start(two)
    line = f'agent_hub_device_start_failures{{device="{device}"}} 1'
    with two.hub.pool.connection() as connection:
        written = textfile.write(connection, tmp_path, two.hub.clock().timestamp())
    assert line in written.read_text(encoding="utf-8").splitlines()
    two.execute("UPDATE hub.device SET state = 'removed' WHERE id = %s", device)
    with two.hub.pool.connection() as connection:
        written = textfile.write(connection, tmp_path, two.hub.clock().timestamp())
    assert not [
        item
        for item in written.read_text(encoding="utf-8").splitlines()
        if item.startswith("agent_hub_device_start_failures{")
    ]


def test_a_failed_work_vm_start_counts_for_the_device_of_the_operation(two: Desk) -> None:
    """The operation's own device counts (not where its session is now), once per session: a session whose work VM
    failed to start three times counts once. A request the runner answered without starting anything
    (`workvm_unavailable`: work VMs not switched on, not ready, the volume away) or refused does not count."""
    task, session = two.started()
    device = str(two.session(session)["device_id"])
    failed_request(two, task, session, "workvm_unavailable")
    failed_request(two, task, session, "params_invalid")
    assert counts(two) == {}
    for _ in range(3):
        failed_request(two, task, session)
    assert counts(two) == {device: 1}
    # a second session with a failed request there counts as a second one
    task2, session2 = two.started()
    on = str(two.session(session2)["device_id"])
    failed_request(two, task2, session2)
    assert counts(two) == ({device: 2} if on == device else {device: 1, on: 1})
    # the operation names the device it ran on: the count follows it, not the session's row
    elsewhere = other(two, device).id
    two.execute("UPDATE hub.operation SET device_id = %s WHERE session_id = %s", elsewhere, session)
    assert counts(two)[elsewhere] >= 1
    with two.hub.pool.connection() as connection:
        assert health.failures(connection, two.hub.clock(), [device]) == ({device: 1} if on == device else {})
        assert health.failures(connection, two.hub.clock(), []) == {}


def given_up(
    desk: Desk,
    session: str,
    target: str,
    *,
    state: str = "cancelled",
    reason: str | None = None,
    started: bool = True,
    lasted: float = 0,
) -> None:
    """A placement of a VM of the session on `target` that the hub made now, that started now unless `started` is
    False, and that ended `lasted` seconds later in `state` with `reason` (None: the word of a VM its source gave
    up)."""
    now = desk.hub.clock()
    ticket = new_id().replace("-", "")[-16:]
    desk.execute(
        "INSERT INTO hub.work_start (session_id, caller, ticket, cpus, memory_mib, kind, created_at, expires_at,"
        " retry_at, closed_at, disk_mib) SELECT id, device_id, %s, 1, 2048, 'work', %s, %s, %s, %s, 15360"
        " FROM hub.session WHERE id = %s",
        ticket,
        *(now, now, now, now),
        session,
    )
    desk.execute(
        "INSERT INTO hub.work_placement (id, work_start, session_id, task_id, source, target, cpus, memory_mib,"
        " disk_mib, state, reason, created_at, expires_at, started_at, ended_at) SELECT %s, w.seq, s.id, s.task_id,"
        " s.device_id, %s, 1, 2048, 15360, %s, %s, %s, %s, %s::timestamptz,"
        " %s::timestamptz + make_interval(secs => %s) FROM hub.work_start w"
        " JOIN hub.session s ON s.id = w.session_id WHERE w.ticket = %s",
        new_id(),
        target,
        state,
        health.GIVEN_UP if reason is None else reason,
        *(now, now, now if started else None, now, lasted),
        ticket,
    )


def unanswered(
    desk: Desk,
    task: str,
    session: str,
    target: str,
    *,
    kind: str = "workvm.request",
    code: str = health.PLACED_UNANSWERED,
    state: str = "cancelled",
    reason: str | None = None,
    started: bool = True,
    waited: float = 5,
    lasted: float = 0,
) -> None:
    """An operation of the session that failed with `code` 20 seconds after its VM started, and a placement of that VM
    on `target` that started `waited` seconds after the request and ended `lasted` seconds later (`given_up`)."""
    found = operation(desk, task, session, kind, "failed")
    desk.hub.clock.advance(waited)
    given_up(desk, session, target, state=state, reason=reason, started=started, lasted=lasted)
    desk.hub.clock.advance(20)
    desk.execute(
        "UPDATE hub.operation SET error_code = %s, finished_at = %s WHERE id = %s", code, desk.hub.clock(), found
    )


def started_now(desk: Desk) -> tuple[str, str]:
    """A new task and its main session on a device: `unanswered` moves the clock, so both devices report first."""
    desk.online(desk.scene.device)
    desk.online(desk.scene.other_device)
    return desk.started()


def test_a_placed_vm_that_started_and_never_answered_counts_for_its_target(two: Desk, tmp_path: Path) -> None:
    """The outage of 2026-12-31: the hub placed the VM of a start on another device, it started there, its first call
    got no answer, and the source gave it up inside a request that failed `workvm_unavailable`. The request alone
    counts nowhere; with the placement it counts for the target, not for the session's device, once per session - a
    work VM and the test VM of a run alike -, and the textfile names it."""
    task, session = two.started()
    device = str(two.session(session)["device_id"])
    target = other(two, device).id
    failed_request(two, task, session, health.PLACED_UNANSWERED)
    assert counts(two) == {}
    unanswered(two, task, session, target)
    assert counts(two) == {target: 1}
    unanswered(two, task, session, target, kind="test.run")  # the same session asks again: once
    assert counts(two) == {target: 1}
    task2, session2 = started_now(two)
    unanswered(two, task2, session2, target, kind="test.run")
    assert counts(two) == {target: 2}
    with two.hub.pool.connection() as connection:
        assert health.failures(connection, two.hub.clock(), [target]) == {target: 2}
        assert health.failures(connection, two.hub.clock(), [device]) == {}
        written = textfile.write(connection, tmp_path, two.hub.clock().timestamp())
    line = f'agent_hub_device_start_failures{{device="{target}"}} 2'
    assert line in written.read_text(encoding="utf-8").splitlines()
    two.hub.clock.advance(health.START_WINDOW_SECONDS + 1)
    assert counts(two) == {}


def test_three_sessions_without_an_answer_take_the_target_out_of_the_placement(two: Desk) -> None:
    """The count is the scheduler's: with `FAILING_THRESHOLD` sessions whose placed VM never answered, the device is
    `failing` in the device lists' figure."""
    device = two.scene.other_device.id
    for _ in range(health.FAILING_THRESHOLD):
        task, session = started_now(two)
        unanswered(two, task, session, device)
    assert health.state_json(counts(two)[device])["failing"] is True


def test_a_placed_vm_given_up_for_another_cause_does_not_count(two: Desk) -> None:
    """Only a VM that started, that its source gave up, and around whose start a start of its session failed without
    an answer: not one that never started (a refusal of the target, counted by nobody as a start), not one the source
    released or the target ended, not one whose request failed for another cause or was no start, and not one that
    started before the failed request began or after it ended."""
    task, session = two.started()
    target = other(two, str(two.session(session)["device_id"])).id
    unanswered(two, task, session, target, started=False)
    unanswered(two, task, session, target, reason="released")
    unanswered(two, task, session, target, reason="session_ended")
    unanswered(two, task, session, target, state="ended")
    unanswered(two, task, session, target, state="lost", reason="device_lost")
    unanswered(two, task, session, target, code="timeout")
    unanswered(two, task, session, target, kind="workvm.release")
    assert counts(two) == {}
    # a VM that ran before the failed request began (a larger one replaced it meanwhile, its keep time passed)
    given_up(two, session, target)
    two.hub.clock.advance(5)
    failed_request(two, task, session, health.PLACED_UNANSWERED)
    assert counts(two) == {}
    # and one that started only after the request had failed
    two.hub.clock.advance(5)
    given_up(two, session, target)
    assert counts(two) == {}
    # the probe reads the session's requests of `REQUEST_SPAN_SECONDS` before the start: one made just inside counts,
    # one made before that is no start that was still under way
    unanswered(two, task, session, target, waited=health.REQUEST_SPAN_SECONDS + 1)
    assert counts(two) == {}
    # a VM that started while an unrelated start was failing and lived on after it: given up long after the request
    # had ended, it is not the VM of that start (the source ends that one before it answers)
    unanswered(two, task, session, target, lasted=20 + health.GIVEN_UP_WITHIN_SECONDS + 1)
    assert counts(two) == {}
    unanswered(two, task, session, target, waited=health.REQUEST_SPAN_SECONDS - 1)
    assert counts(two) == {target: 1}
    # a VM whose end the hub took late, still within `GIVEN_UP_WITHIN_SECONDS` of the request's end, counts
    task2, session2 = started_now(two)
    target2 = other(two, str(two.session(session2)["device_id"])).id
    unanswered(two, task2, session2, target2, lasted=20 + health.GIVEN_UP_WITHIN_SECONDS - 1)
    assert sum(counts(two).values()) == 2


def test_a_session_whose_start_and_work_vm_failed_counts_once(two: Desk) -> None:
    task, session = two.started()
    device = str(two.session(session)["device_id"])
    failed_request(two, task, session)
    two.walk(session, "vm_assigning", "vm_ready", "sandbox_ready", "agent_starting", device=device_actor(two, device))
    two.transition(session, "failed", "agent_start_failed", device=device_actor(two, device))
    assert counts(two) == {device: 1}


def test_a_child_session_whose_start_failed_counts(two: Desk) -> None:
    """03-api.md section 4.6.2 point 8: main or child sessions."""
    _task, main = two.started()
    device = str(two.session(main)["device_id"])
    actor = device_actor(two, device)
    two.walk(main, "vm_assigning", "prompt_delivering", "working", device=actor)
    child = new_id()
    two.execute(
        "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, device_id, depth, parent_session_id, state,"
        " created_at) SELECT %s, task_id, org_id, wg_id, owner_id, device_id, 1, id, 'suspended', created_at"
        " FROM hub.session WHERE id = %s",
        child,
        main,
    )
    two.transition(child, "resuming", device=actor)
    two.transition(child, "failed", "sandbox_failed", device=actor)
    assert counts(two) == {device: 1}


RUNNER_START_CAUSES = (
    "vm_start_failed",
    "sandbox_failed",
    "agent_start_failed",
    "guest_unreachable",
    "vm_set_aside",
    "delivery_failed",
)
"""The start causes the runner reports, written out (not read from `health.START_CAUSES`), so a cause dropped there
fails its case here."""


def test_the_start_causes_are_the_runners_and_the_watchdogs() -> None:
    assert set(health.START_CAUSES) == {*RUNNER_START_CAUSES, "stalled"}


@pytest.mark.parametrize("cause", RUNNER_START_CAUSES)
def test_every_start_cause_the_runner_reports_is_avoided_and_counted(two: Desk, cause: str) -> None:
    """Each start cause end to end: the session fails with it before it ever worked (`delivery_failed` in
    `prompt_delivering`, the last stage of the start chain, where the runner reports it), its attempt avoids the device
    and goes to the other one, and the device counts once. `stalled` comes from the watchdog (next test)."""
    _task, first = two.started()
    device = str(two.session(first)["device_id"])
    actor = device_actor(two, device)
    chain = ("vm_assigning", "vm_ready", "sandbox_ready", "agent_starting")
    two.walk(first, *chain, *(("prompt_delivering",) if cause == "delivery_failed" else ()), device=actor)
    two.transition(first, "failed", cause, device=actor)
    assert two.session(first)["state"] == "failed"
    attempt = attempt_of(two, first)
    with two.hub.pool.connection() as connection:
        assert health.avoided(connection, attempt) == device
    assert counts(two) == {device: 1}
    two.hub.clock.advance(recovery.BACKOFF_SECONDS[0] + 1)
    two.online(two.scene.device)
    two.online(two.scene.other_device)
    assert place(two) == 1
    assert str(two.session(attempt)["device_id"]) == other(two, device).id


def test_a_start_that_hangs_is_avoided_and_counted(two: Desk) -> None:
    """The hub's watchdog ends a start that does not end on an online device `failed` `stalled`: before the session
    ever worked that is a start failure - its attempt goes to the other device, and the device counts once."""
    _task, first = two.started()
    device = str(two.session(first)["device_id"])
    two.walk(first, "vm_assigning", "vm_ready", "sandbox_ready", "agent_starting", device=device_actor(two, device))
    two.hub.clock.advance(watchdog.MAX_SECONDS["agent_starting"] + 1)
    two.online(two.scene.device)
    two.online(two.scene.other_device)
    assert watchdog.run(two.hub.app.state.hub) == 1
    assert (two.session(first)["state"], two.session(first)["state_reason"]) == ("failed", "stalled")
    attempt = attempt_of(two, first)
    with two.hub.pool.connection() as connection:
        assert health.avoided(connection, attempt) == device
    assert counts(two) == {device: 1}
    two.hub.clock.advance(recovery.BACKOFF_SECONDS[0] + 1)
    two.online(two.scene.device)
    two.online(two.scene.other_device)
    assert place(two) == 1
    assert str(two.session(attempt)["device_id"]) == other(two, device).id


def test_a_stalled_resume_of_a_session_that_worked_is_avoided_but_no_start_failure(two: Desk) -> None:
    """A session that worked and then hung in its resume on an online device (task 01a29cae, 2026-12-22): its attempt
    goes to the other device while one is eligible, and the device does not count - it is no failed start."""
    task, first = two.started()
    device = str(two.session(first)["device_id"])
    actor = device_actor(two, device)
    two.walk(first, "vm_assigning", "prompt_delivering", "working", "idle", "suspended", device=actor)
    two.hub.clock.advance(1)
    two.prompt(two.scene.writer, task)
    two.transition(first, "resuming", device=actor)
    two.hub.clock.advance(watchdog.MAX_SECONDS["resuming"] + 1)
    two.online(two.scene.device)
    two.online(two.scene.other_device)
    assert watchdog.run(two.hub.app.state.hub) == 1
    assert (two.session(first)["state"], two.session(first)["state_reason"]) == ("failed", "stalled")
    attempt = attempt_of(two, first)
    with two.hub.pool.connection() as connection:
        assert health.avoided(connection, attempt) == device
    assert counts(two) == {}
    two.hub.clock.advance(recovery.BACKOFF_SECONDS[0] + 1)
    two.online(two.scene.device)
    two.online(two.scene.other_device)
    assert place(two) == 1
    assert str(two.session(attempt)["device_id"]) == other(two, device).id


def test_a_removed_device_has_no_count_in_the_textfile(two: Desk) -> None:
    """Its series ends with the removal, so the alert never names a device that no longer exists."""
    _task, _first, device = failed_start(two)
    assert counts(two) == {device: 1}
    two.execute("UPDATE hub.device SET state = 'removed' WHERE id = %s", device)
    assert counts(two) == {}


def test_failures_leave_the_window(two: Desk) -> None:
    _task, _first, device = failed_start(two)
    assert counts(two) == {device: 1}
    two.hub.clock.advance(health.START_WINDOW_SECONDS + 1)
    assert counts(two) == {}


def test_a_device_whose_starts_keep_failing_gets_no_new_task(two: Desk) -> None:
    """Three failed starts on one device in the window: the next new task goes to the other device although both
    report the same score and the failing one has the smaller ID. The failures are put on one device by taking the
    other offline meanwhile (equal devices take turns, ADR-1452)."""
    two.offline(two.scene.other_device)
    devices = {failed_start(two)[2] for _ in range(health.FAILING_THRESHOLD)}
    two.online(two.scene.other_device)
    # the recovery attempts wait for their backoff and are not placed here: every failure is on the same device
    [failing] = devices
    assert counts(two) == {failing: health.FAILING_THRESHOLD}
    _task, session = two.started()
    assert str(two.session(session)["device_id"]) == other(two, failing).id
