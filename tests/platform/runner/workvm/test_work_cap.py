"""Ordinary work VMs have exactly one core while the hub says so (ADR-1836, `agent_runner.workvm.work_cap`): the
cap and the scopes it holds for come from the device state, every path that starts, resumes or gives a job to a work VM
of such a scope applies it, a larger VM from before the cap is drained without being deleted, and the test VM of one
`test.run` and the VM of one CI check keep their sizes. Against a migrated store, a fake Lima, a fake job helper and a
fake guest (`kit.py`)."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from agent_runner import vm_size
from agent_runner.github import snapshot
from agent_runner.operations.extensions import OperationFailed
from agent_runner.workvm import manager as manager_module
from agent_runner.workvm import records, work_cap
from agent_runner.workvm import session_request as amender
from agent_runner.workvm.manager import (
    BROWSER_SCOPE,
    CI_SCOPE,
    LOGIN_SCOPE,
    PLACED_SCOPE,
    RUN_SCOPE,
    CallFailed,
    WorkVms,
)
from agent_runner.workvm.service import install
from agent_runner.workvm.session_request import harness_line

from .kit import World, session
from .test_sizing import ctx, guest, live, run, runs_for

DECLARED = b"#!/bin/bash\n# agent-resources: cpus=8 memory=16GiB\nset -e\n"
SCOPES = ["task", "session", "browser"]
"""The scopes the hub names (`agent_hub.sessions.work_cap.WORK_CAP_SCOPES`)."""
ONE = work_cap.Cap(1, frozenset(SCOPES))


@pytest.fixture
def world(migrated_dsn: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> World:
    created = World(dsn=migrated_dsn, tmp=tmp_path)
    created.workspace = {"ci.sh": DECLARED}
    created.scripts.update({"bash ci.sh": (b"ok\n", "exited", 0), "make": (b"ok\n", "exited", 0)})

    async def guest_for(env: Any, local: Any) -> Any:
        return created.guest()

    monkeypatch.setattr(snapshot, "guest_for", guest_for)
    return created


def capped(vms: WorkVms, cap: work_cap.Cap | None = ONE) -> WorkVms:
    """The hub names the cap and its scopes (the device state) and the default size of 1 core."""
    vms.deps.work_max_cpus = lambda: cap
    vms.deps.default_cpus = lambda: 1
    return vms


def unreadable() -> work_cap.Cap | None:
    return work_cap.of({"work_max_cpus": "1", "work_cap_scopes": SCOPES})


# -- the device state --------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("desired", "cap"),
    [
        ({}, None),
        ({"work_max_cpus": None}, None),
        ({"work_max_cpus": None, "work_cap_scopes": None}, None),
        ({"work_max_cpus": 1, "work_cap_scopes": SCOPES}, ONE),
    ],
)
def test_the_cap_comes_from_the_device_state(desired: dict[str, Any], cap: work_cap.Cap | None) -> None:
    """Null (the switch off) and absent (an older hub, which has no such decision): the class table applies."""
    assert work_cap.of(desired) == cap


@pytest.mark.parametrize(
    "desired",
    [
        *({"work_max_cpus": value, "work_cap_scopes": SCOPES} for value in ("1", 0, -1, True, 1.5, [1], {"cpus": 1})),
        {"work_max_cpus": 1},
        {"work_max_cpus": 1, "work_cap_scopes": None},
        {"work_max_cpus": 1, "work_cap_scopes": []},
        {"work_max_cpus": 1, "work_cap_scopes": "task"},
        {"work_max_cpus": 1, "work_cap_scopes": ["task", 1]},
    ],
)
def test_a_malformed_cap_or_one_without_its_scopes_is_a_visible_failure(desired: dict[str, Any]) -> None:
    with pytest.raises(work_cap.CapMissing):
        work_cap.of(desired)


def test_no_device_state_yet_is_no_permission() -> None:
    """A runner that holds no device state at all (after a restart, before the hub answered) never escapes a cap it has
    not read."""
    with pytest.raises(work_cap.CapMissing):
        work_cap.of(None)


def test_the_purpose_comes_from_the_scope_alone() -> None:
    assert [work_cap.purpose(scope) for scope in ("task", "session", "browser", "run", "ci", "login")] == [
        "work",
        "work",
        "work",
        "test_run",
        "ci",
        "work",
    ]
    assert work_cap.reports_purpose({"report_vm_purpose": True})
    assert not work_cap.reports_purpose({"report_vm_purpose": "true"})
    assert not work_cap.reports_purpose({})
    assert not work_cap.reports_purpose(None)
    assert work_cap.reports_run_remains({"report_run_remains": True})
    for desired in ({"report_run_remains": "true"}, {"report_run_remains": False}, {}, None):
        assert not work_cap.reports_run_remains(desired), desired
    assert {scope for scope in ("task", "session", "browser", "run", "ci", "login") if ONE.holds(scope)} == set(SCOPES)


def test_the_scope_of_a_work_start_is_named_only_to_a_hub_that_takes_it() -> None:
    """contracts/changes/ML-18-PLACED-VM-SCOPE.md: a work start names its scope only while the device state carries
    `work_start_scope` true, and never a scope the contract does not know."""
    assert work_cap.names_scope({"work_start_scope": True})
    for desired in ({"work_start_scope": "true"}, {"work_start_scope": False}, {}, None):
        assert not work_cap.names_scope(desired), desired
    for scope in ("task", "session", "browser", "run"):
        assert work_cap.start_scope(scope, True) == {"scope": scope}
        assert work_cap.start_scope(scope, False) == {}
    for scope in ("ci", "login", "placed", ""):
        assert work_cap.start_scope(scope, True) == {}


def test_what_a_placed_vm_is_for_follows_its_order_and_the_hub() -> None:
    """The order's scope decides; an order without one is an ordinary work VM from a hub that names scopes, and the VM
    of #4329 (None: the bound of the test VMs alone) from one before them; an unknown scope is never a test VM."""
    assert work_cap.placed_scope({"scope": "run"}, True) == "run"
    assert work_cap.placed_scope({"scope": "session"}, True) == "session"
    assert work_cap.placed_scope({}, True) == work_cap.ORDINARY == "task"
    assert work_cap.placed_scope({}, False) is None
    for odd in ("ci", "placed", 1, ["run"]):
        assert work_cap.placed_scope({"scope": odd}, True) == "task", odd
    assert work_cap.purpose(work_cap.placed_scope({"scope": "run"}, True) or "") == "test_run"
    assert work_cap.purpose(work_cap.placed_scope({}, True) or "") == "work"


def test_the_sentences_are_printable_and_actionable() -> None:
    refused = work_cap.refusal(1, "the resource declaration ci.sh:2 (cpus=8 memory=16GiB) asks for 8")
    assert "exactly 1 CPU core" in refused
    assert "ci.sh:2" in refused
    assert "test.run" in refused
    assert "12 cores" not in refused  # no list of sizes outside the catalogue
    assert "1, 2, 4" not in refused
    drain = work_cap.drain(1, "wvm-0123abcd", 4)
    for part in ("wvm-0123abcd", "has 4", "workvm_output", "workvm_sync direction from_vm", "workvm.release"):
        assert part in drain
    for text in (refused, drain, work_cap.MISSING, harness_line(1)):
        assert text.isascii()
        assert text.isprintable()
        assert len(text) <= 1024
    line = harness_line(1)
    assert "A cpus other than 1 is refused with vm_size_invalid" in line  # the guest's code for an explicit cpus
    assert "declaration (agent-resources) above 1 is refused as well (params_invalid of workvm_exec" in line
    assert "cpus above 1 for workvm_exec" not in line


# -- the session context -----------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("cap", "core", "line"),
    [
        (ONE, False, True),
        (ONE, True, False),
        (None, False, False),
        (work_cap.Cap(1, frozenset({"browser"})), False, False),
        ("unreadable", False, False),
    ],
)
def test_a_session_learns_the_cap_from_its_context(
    world: World, monkeypatch: pytest.MonkeyPatch, cap: Any, core: bool, line: bool
) -> None:
    """The amender adds the line `Work VM size` while the hub caps the task VMs, also on a resume, and nothing without
    a cap or while it is unreadable (the refusal says so then). A guest with the change HARNESS-CORE gets no line: its
    topic `work-vm` names the size."""

    async def current_guest(_pool: Any, _vm: str | None, feature: Any) -> bool:
        assert feature.name == "HARNESS-CORE"
        return core

    monkeypatch.setattr(amender, "current_guest", current_guest)

    async def body(vms: WorkVms) -> str:
        context = SimpleNamespace(pool=None)
        install(context, vms)
        if cap == "unreadable":
            vms.deps.work_max_cpus = unreadable
        else:
            capped(vms, cap)
        request: dict[str, Any] = {"harness": {"context_markdown": "Context.\n"}}
        await amender.amend(context, session(), request)
        return str(request["harness"]["context_markdown"])

    found = world.run(body)
    assert found == ("Context.\n" + harness_line(1) if line else "Context.\n")
    assert [item.on_resume for item in amender.AMENDERS] == [True]


# -- new ordinary work VMs ---------------------------------------------------------------------------------------------


@pytest.mark.parametrize("params", [{}, {"cpus": 1}])
def test_a_request_without_a_size_or_of_one_core_gets_one_core(world: World, params: dict[str, Any]) -> None:
    result = world.run(lambda vms: capped(vms).request(session(), params))
    assert result["cpus"] == 1
    assert [vm.cpus for vm in live(world)] == [1]


@pytest.mark.parametrize("cpus", [2, 4, 8])
def test_a_larger_request_is_refused_before_any_vm(world: World, cpus: int) -> None:
    async def body(vms: WorkVms) -> OperationFailed:
        with pytest.raises(OperationFailed) as caught:
            await capped(vms).request(session(), {"cpus": cpus})
        return caught.value

    failed = world.run(body)
    assert failed.code == "vm_size_invalid"
    assert f"cpus {cpus} asks for {cpus}" in str(failed.message)
    assert "exactly 1 CPU core" in str(failed.message)
    assert live(world) == []
    assert world.started == []


def test_a_request_whose_script_declares_more_is_refused_naming_the_declaration(world: World) -> None:
    async def body(vms: WorkVms) -> OperationFailed:
        await guest(vms)
        with pytest.raises(OperationFailed) as caught:
            await capped(vms).request(session(), {"command": "bash ci.sh"})
        return caught.value

    failed = world.run(body)
    assert failed.code == "vm_size_invalid"
    assert "the resource declaration ci.sh:2 (cpus=8 memory=16GiB) asks for 8" in str(failed.message)
    assert live(world) == []


def test_both_sources_are_named_with_their_own_cores(world: World) -> None:
    """Review 1 of #1836: the call's cpus and the declaration, each with its own number."""

    async def body(vms: WorkVms) -> OperationFailed:
        await guest(vms)
        with pytest.raises(OperationFailed) as caught:
            await capped(vms).request(session(), {"command": "bash ci.sh", "cpus": 4})
        return caught.value

    message = str(world.run(body).message)
    assert "cpus 4 asks for 4" in message
    assert "ci.sh:2 (cpus=8 memory=16GiB) asks for 8" in message


def test_a_subagents_own_request_is_capped_too(world: World) -> None:
    async def body(vms: WorkVms) -> OperationFailed:
        with pytest.raises(OperationFailed) as caught:
            await capped(vms).request(session(parent_id="0193002d-0000-7000-8000-000000000001"), {"cpus": 4})
        return caught.value

    assert world.run(body).code == "vm_size_invalid"
    assert live(world) == []


@pytest.mark.parametrize(
    ("tool", "arguments", "named"),
    [
        ("workvm_exec", run("bash ci.sh"), "ci.sh:2"),
        ("workvm_exec", run("make", cpus=4), "cpus 4"),
        ("workvm_browse", {"url": "https://example.com/", "cpus": 2}, "cpus 2"),
    ],
)
def test_an_implicit_start_above_the_cap_is_refused_before_any_vm(
    world: World, tool: str, arguments: dict[str, Any], named: str
) -> None:
    async def body(vms: WorkVms) -> CallFailed:
        await guest(vms)
        with pytest.raises(CallFailed) as caught:
            await capped(vms).call(None, session(), tool, arguments)
        return caught.value

    failed = world.run(body)
    assert failed.error == "params_invalid"
    assert named in failed.message
    assert "test.run" in failed.message
    assert live(world) == []
    assert world.started == []


def test_an_implicit_start_without_a_size_runs_on_one_core(world: World) -> None:
    async def body(vms: WorkVms) -> dict[str, Any]:
        await guest(vms)
        return await capped(vms).call(None, session(), "workvm_exec", run("make"))

    result = world.run(body)
    assert result["exit_code"] == 0
    assert [vm.cpus for vm in live(world)] == [1]


def test_a_start_queued_before_the_cap_takes_nothing_once_the_cap_came(world: World) -> None:
    """The cap is read again at every try of the capacity queue: a start that passed its first check before the switch
    claims no slot afterwards."""
    answers = iter([None])

    def cap() -> work_cap.Cap | None:
        return next(answers, ONE)

    async def body(vms: WorkVms) -> OperationFailed:
        vms.deps.work_max_cpus = cap
        with pytest.raises(OperationFailed) as caught:
            await vms.obtain(session(), scope="task", cpus=4)
        return caught.value

    assert world.run(body).code == "vm_size_invalid"
    assert live(world) == []


def test_the_platform_browser_starts_with_the_cap(world: World) -> None:
    async def body(vms: WorkVms) -> tuple[int, int, int]:
        capped(vms)
        return (
            vms.cores_for(BROWSER_SCOPE, 4),
            capped(vms, None).cores_for(BROWSER_SCOPE, 4),
            capped(vms).cores_for(LOGIN_SCOPE, 4),
        )

    assert world.run(body) == (1, 4, 4)


# -- the two kinds of test VM ------------------------------------------------------------------------------------------


@pytest.mark.parametrize("scope", [RUN_SCOPE, CI_SCOPE])
def test_a_test_vm_keeps_its_size(world: World, scope: str) -> None:
    """Only the runner's own executors set the scopes `run` (one `test.run`) and `ci` (one CI check), which the hub
    leaves out of the cap."""

    async def body(vms: WorkVms) -> int:
        capped(vms)
        choice = vms.size_for(None, 8, scope=scope)
        assert choice is not None
        vm = await vms.obtain(session(), scope=scope, cpus=choice.cpus)
        return vm.cpus

    assert world.run(body) == 8


def test_the_exemption_follows_the_hubs_scopes_never_a_callers_input(world: World) -> None:
    """A task VM is capped; the run scope only while the hub leaves it out: were the hub to name it, it would be capped
    too - the runner has no exemption of its own."""

    async def body(vms: WorkVms) -> None:
        capped(vms)
        with pytest.raises(OperationFailed):
            vms.size_for(None, 4)
        assert vms.size_for(None, 4, scope=RUN_SCOPE) is not None
        capped(vms, work_cap.Cap(1, frozenset({*SCOPES, RUN_SCOPE})))
        with pytest.raises(OperationFailed):
            vms.size_for(None, 4, scope=RUN_SCOPE)

    world.run(body)


# -- the test VM of test.run is no work VM (#2481) ---------------------------------------------------------------------


@pytest.mark.parametrize(
    ("params", "cpus"), [({}, 1), ({"cpus": 1}, 1), ({"cpus": 2}, 2), ({"cpus": 4}, 4), ({"cpus": 8}, 8)]
)
def test_a_test_run_gets_the_cores_it_names_under_the_cap(world: World, params: dict[str, Any], cpus: int) -> None:
    """The hub caps the work VMs (`ONE`): a test run gets the cores it names, 1 core when it names none."""
    world.workspace = {}

    async def body(vms: WorkVms) -> dict[str, Any]:
        return await runs_for(capped(vms)).execute(ctx({"kind": "unit", "command": "make", **params}))

    result = world.run(body)
    assert (result["state"], result["resources"]["cpus"]) == ("passed", cpus)


def test_a_test_run_gets_the_cores_its_script_declares_under_the_cap(world: World) -> None:
    async def body(vms: WorkVms) -> dict[str, Any]:
        return await runs_for(capped(vms)).execute(ctx({"kind": "unit", "command": "bash ci.sh"}))

    assert world.run(body)["resources"]["cpus"] == 8


def sized(world: World, **changes: Any) -> None:
    world.workspace = {}
    world.settings = manager_module.Settings(**{**world.settings.__dict__, **changes})


async def sizes(vms: WorkVms) -> list[tuple[int, int]]:
    """The cores and the RAM of every VM the runner recorded, also one that ended."""
    async with vms.deps.db.connection() as conn:
        cursor = await conn.execute("SELECT cpus, memory_mib FROM runner.workvm ORDER BY created_at")
        return [(int(row[0]), int(row[1])) for row in await cursor.fetchall()]


@pytest.mark.parametrize(("vm_class", "cpus", "memory_mib"), [("M6", 12, 24_576), ("M5", 16, 49_152)])
def test_the_default_limit_of_the_device_holds_no_test_run(
    world: World, vm_class: str, cpus: int, memory_mib: int
) -> None:
    """More than the device's default of 8 cores is granted where the device physically has them, with the RAM of the
    size table; every other VM keeps the limit."""
    sized(world, vm_class=vm_class, run_max_cpus=cpus)

    async def body(vms: WorkVms) -> tuple[dict[str, Any], str, list[tuple[int, int]]]:
        capped(vms, None)
        result = await runs_for(vms).execute(ctx({"kind": "unit", "command": "make", "cpus": cpus}))
        with pytest.raises(OperationFailed) as caught:
            await vms.check_new(session(), cpus=cpus)
        return result, caught.value.code, await sizes(vms)

    result, other, recorded = world.run(body)
    assert result["state"] == "passed"
    assert result["resources"]["cpus"] == cpus
    assert recorded == [(cpus, memory_mib)]
    assert other == "limit_exceeded"


@pytest.mark.parametrize(("vm_class", "cpus", "memory_mib"), [("M6", 12, 24_576), ("M5", 16, 49_152)])
def test_the_default_limit_of_the_device_holds_no_ci_check(
    world: World, vm_class: str, cpus: int, memory_mib: int
) -> None:
    """The VM of a CI check is no work VM either (ADR-2054): a check of the former size `xlarge` starts on a device that
    has the cores, although the device's default for work VMs is 8 (2026-12-28: it ended `limit_exceeded`)."""
    sized(world, vm_class=vm_class, run_max_cpus=cpus)

    async def body(vms: WorkVms) -> tuple[int, list[tuple[int, int]]]:
        vm = await vms.obtain(session(), scope=CI_SCOPE, cpus=vm_size.from_old_name("xlarge", vm_class), kind="ci")
        return vm.cpus, await sizes(vms)

    assert world.run(body) == (cpus, [(cpus, memory_mib)])


@pytest.mark.parametrize(
    ("scope", "largest"),
    [
        ("task", 8),
        ("session", 8),
        (BROWSER_SCOPE, 8),
        (LOGIN_SCOPE, 8),
        (RUN_SCOPE, 16),
        (CI_SCOPE, 16),
        (PLACED_SCOPE, 16),
    ],
)
def test_only_a_work_vm_is_held_to_the_limit_of_work_vms(scope: str, largest: int) -> None:
    """The test VM, the CI VM and the VM the hub placed here, whose size the hub decided, have the bound of the
    hardware; without one of its own (None) the limit holds all."""
    settings = manager_module.Settings(
        slots=1,
        max_cpus=8,
        idle_seconds=60,
        queue_seconds=60,
        ssh_port_base=1,
        test_mode=True,
        vm_class=vm_size.M5,
        run_max_cpus=16,
    )
    assert settings.largest(scope) == largest
    assert replace(settings, run_max_cpus=None).largest(scope) == 8


def test_a_ci_check_above_the_device_is_refused_with_its_largest_size(world: World) -> None:
    """More cores than the device has, or than a person limited it to, start no VM."""
    sized(world, run_max_cpus=4)

    async def body(vms: WorkVms) -> tuple[OperationFailed, OperationFailed]:
        with pytest.raises(OperationFailed) as sized_so:
            vms.size_for(None, 8, scope=CI_SCOPE)
        with pytest.raises(OperationFailed) as caught:
            await vms.obtain(session(), scope=CI_SCOPE, cpus=8, kind="ci")
        return sized_so.value, caught.value

    sizing, failed = world.run(body)
    assert (sizing.code, failed.code) == ("limit_exceeded", "limit_exceeded")
    assert str(sizing.message).startswith(manager_module.TEST_SIZE_LIMIT)
    assert failed.message == f"{manager_module.TEST_SIZE_LIMIT} It gives one at most 4 CPU cores."
    assert live(world) == []


@pytest.mark.parametrize("largest", [8, 4])  # what the device has, or what a person limited it to
@pytest.mark.parametrize("declared", [False, True])
def test_a_test_run_above_the_device_names_its_largest_size(world: World, largest: int, declared: bool) -> None:
    """More cores than the device gives are refused at once with the largest size it gives; no VM starts."""
    sized(world, run_max_cpus=largest)
    params: dict[str, Any] = {"command": "make", "cpus": 12}
    if declared:
        world.workspace = {"ci.sh": DECLARED.replace(b"cpus=8 memory=16GiB", b"cpus=12")}
        params = {"command": "bash ci.sh"}

    async def body(vms: WorkVms) -> OperationFailed:
        with pytest.raises(OperationFailed) as caught:
            await runs_for(capped(vms)).execute(ctx({"kind": "unit", **params}))
        return caught.value

    failed = world.run(body)
    assert failed.code == "limit_exceeded"
    assert f"at most {largest} CPU cores" in str(failed.message)
    assert RULE not in str(failed.message)
    assert live(world) == []
    assert world.started == []


# -- the default is 1 core, more only by an explicit number (the owner's rule of 2026-12-24, KONZEPT E-97) -------------


@pytest.mark.parametrize("vm_class", ["M6", "M5"])
@pytest.mark.parametrize("cap", [None, ONE])
@pytest.mark.parametrize("script", [None, b"#!/bin/bash\nmake -j8\n"])
def test_a_test_run_without_a_number_gets_exactly_one_core(
    world: World, vm_class: str, cap: work_cap.Cap | None, script: bytes | None
) -> None:
    """Neither `cpus` nor a declaration: 1 core and its 2 GiB, however large and free the device is."""
    sized(world, vm_class=vm_class, max_cpus=16, run_max_cpus=max(vm_size.offered(vm_class)))
    if script is not None:
        world.workspace = {"ci.sh": script}

    async def body(vms: WorkVms) -> tuple[dict[str, Any], list[tuple[int, int]]]:
        command = "make" if script is None else "bash ci.sh"
        result = await runs_for(capped(vms, cap)).execute(ctx({"kind": "unit", "command": command}))
        return result, await sizes(vms)

    result, recorded = world.run(body)
    assert result["resources"]["cpus"] == 1
    assert recorded == [(1, 2048)]


@pytest.mark.parametrize("source", ["request", "declaration"])
@pytest.mark.parametrize("cpus", [3, 5, 9])
def test_a_number_that_is_no_size_is_refused_never_rounded(world: World, source: str, cpus: int) -> None:
    sized(world, run_max_cpus=12)
    params: dict[str, Any] = {"command": "make", "cpus": cpus}
    if source == "declaration":
        world.workspace = {"ci.sh": f"#!/bin/bash\n# agent-resources: cpus={cpus}\n".encode()}
        params = {"command": "bash ci.sh"}

    async def body(vms: WorkVms) -> str:
        with pytest.raises(OperationFailed) as caught:
            await runs_for(capped(vms)).execute(ctx({"kind": "unit", **params}))
        return caught.value.code

    assert world.run(body) == "vm_size_invalid"
    assert world.started == []


def test_without_the_hubs_default_no_other_number_is_taken(world: World) -> None:
    sized(world, run_max_cpus=12)

    async def body(vms: WorkVms) -> str:
        capped(vms).deps.default_cpus = lambda: None
        with pytest.raises(OperationFailed) as caught:
            await runs_for(vms).execute(ctx({"kind": "unit", "command": "make"}))
        return caught.value.code

    assert world.run(body) == "vm_size_invalid"
    assert world.started == []


# -- an older hub that still names the scope `run` ---------------------------------------------------------------------

ALL = work_cap.Cap(1, frozenset({*SCOPES, RUN_SCOPE}))
"""The cap an older hub names while its switch `work_vm_one_core_all` is on: the scope `run` as well (before #2481)."""
RULE = "owner decision of 2026-12-22, KONZEPT E-97, ADR-2054"


def test_the_scopes_of_every_work_vm_come_from_the_device_state() -> None:
    assert work_cap.of({"work_max_cpus": 1, "work_cap_scopes": [*SCOPES, "run"]}) == ALL
    assert {scope for scope in ("task", "session", "browser", "run", "ci", "login") if ALL.holds(scope)} == {
        *SCOPES,
        "run",
    }


def test_no_sentence_offers_a_larger_work_vm() -> None:
    """The owner's decision of 2026-12-22 ("grössere arbeits vm dürfen gar nicht angeboten werden"): no sentence points
    to more cores for a work VM; each refusal names the rule and that tests run in a test VM."""
    refused = work_cap.refusal(1, "cpus 4 asks for 4")
    drain = work_cap.drain(1, "wvm-0123abcd", 4)
    for text in (refused, drain, harness_line(1)):
        assert "keeps its sizes" not in text
        assert "need more cores" not in text
        assert text.isascii()
        assert text.isprintable()
        assert len(text) <= 1024
    for text in (refused, drain):
        assert RULE in text
        assert text.endswith(work_cap.CLOSING)
    assert "cpus 4 asks for 4" in refused
    assert "cpus=1" in refused


def test_the_line_names_the_work_vms_alone() -> None:
    line = harness_line(1)
    assert "test.run" not in line
    assert "workvm.request and the platform browser) has exactly 1 CPU core" in line


@pytest.mark.parametrize("cpus", [2, 4, 8, 12])
def test_a_test_run_above_the_cap_is_refused_before_its_vm(world: World, cpus: int) -> None:
    """The test VM of one test.run asks for more cores by `cpus`: refused with `vm_size_invalid`, the rule named, and
    no VM starts. A device that gives 12 cores at all shows that the cap refuses, not the device's limit."""
    world.settings = manager_module.Settings(**{**world.settings.__dict__, "max_cpus": 12})

    async def body(vms: WorkVms) -> OperationFailed:
        capped(vms, ALL)
        with pytest.raises(OperationFailed) as caught:
            await runs_for(vms).execute(ctx({"kind": "unit", "command": "make", "cpus": cpus}))
        return caught.value

    failed = world.run(body)
    assert failed.code == "vm_size_invalid"
    assert f"cpus {cpus} asks for {cpus}" in str(failed.message)
    assert RULE in str(failed.message)
    assert live(world) == []
    assert world.started == []


@pytest.mark.parametrize(
    ("declared", "named"),
    [
        (b"#!/bin/bash\n# agent-resources: cpus=8 memory=16GiB\n", "ci.sh:2 (cpus=8 memory=16GiB) asks for 8"),
        (b"#!/bin/bash\n# agent-resources: cpus=2 memory=4GiB disk=30GiB\n", "the resource declaration ci.sh:2"),
        (b"#!/bin/bash\n# agent-resources: cpus=4\n", "the resource declaration ci.sh:2"),
    ],
    ids=["cpus-memory", "cpus-memory-disk", "cpus"],
)
def test_a_test_run_whose_script_declares_more_is_refused(world: World, declared: bytes, named: str) -> None:
    world.workspace = {"ci.sh": declared}

    async def body(vms: WorkVms) -> OperationFailed:
        capped(vms, ALL)
        with pytest.raises(OperationFailed) as caught:
            await runs_for(vms).execute(ctx({"kind": "unit", "command": "bash ci.sh"}))
        return caught.value

    failed = world.run(body)
    assert failed.code == "vm_size_invalid"
    assert named in str(failed.message)
    assert RULE in str(failed.message)
    assert world.started == []


@pytest.mark.parametrize("params", [{}, {"cpus": 1}])
def test_a_test_run_without_a_size_or_of_one_core_runs_on_one_core(world: World, params: dict[str, Any]) -> None:
    world.workspace = {}

    async def body(vms: WorkVms) -> dict[str, Any]:
        capped(vms, ALL)
        return await runs_for(vms).execute(ctx({"kind": "unit", "command": "make", **params}))

    result = world.run(body)
    assert result["resources"]["cpus"] == 1


def test_a_run_vm_obtained_above_the_cap_is_refused(world: World) -> None:
    """The second check at the start itself (`within_cap`), for a start sized before the cap came."""

    async def body(vms: WorkVms) -> OperationFailed:
        capped(vms, ALL)
        with pytest.raises(OperationFailed) as caught:
            await vms.obtain(session(), scope=RUN_SCOPE, cpus=4)
        return caught.value

    failed = world.run(body)
    assert failed.code == "vm_size_invalid"
    assert RULE in str(failed.message)
    assert live(world) == []


def test_the_ci_vm_and_the_browser_under_the_cap_of_every_work_vm(world: World) -> None:
    """A CI check keeps its size, a login VM too; the platform browser has the one core."""

    async def body(vms: WorkVms) -> tuple[int, int, int]:
        capped(vms, ALL)
        choice = vms.size_for(None, 8, scope=CI_SCOPE)
        assert choice is not None
        vm = await vms.obtain(session(), scope=CI_SCOPE, cpus=choice.cpus)
        return vm.cpus, vms.cores_for(BROWSER_SCOPE, 4), vms.cores_for(LOGIN_SCOPE, 4)

    assert world.run(body) == (8, 1, 4)


# -- a larger VM from before the cap -----------------------------------------------------------------------------------


def test_a_larger_vm_from_before_the_cap_starts_no_new_work_and_keeps_its_files(world: World) -> None:
    async def before(vms: WorkVms) -> dict[str, Any]:
        await guest(vms)
        return await capped(vms, None).call(None, session(), "workvm_exec", run("make", cpus=4))

    started = world.run(before)
    assert started["exit_code"] == 0

    async def after(vms: WorkVms) -> tuple[CallFailed, CallFailed, OperationFailed, dict[str, Any]]:
        capped(vms)
        with pytest.raises(CallFailed) as job:
            await vms.call(None, session(), "workvm_exec", run("make"))
        with pytest.raises(CallFailed) as browse:
            await vms.call(None, session(), "workvm_browse", {"url": "https://example.com/"})
        with pytest.raises(OperationFailed) as request:
            await vms.request(session(), {})
        status = await vms.call(None, session(), "workvm_status", {})
        return job.value, browse.value, request.value, status

    job, browse, request, status = world.run(after)
    [vm] = live(world)
    assert vm.cpus == 4
    assert vm.state == "running"
    for failed in (job, browse):
        assert failed.error == "unavailable"
        assert vm.id in failed.message
        assert "workvm.release" in failed.message
    assert request.code == "limit_exceeded"
    assert vm.id in str(request.message)
    assert status["workvm"]["workvm_id"] == vm.id  # the recovery tools stay
    assert any(line.startswith("runner.workvm drained") for line in world.logs)


def test_a_larger_vm_takes_no_job_while_the_cap_is_unreadable(world: World) -> None:
    """The cap the runner cannot read refuses new work on an existing VM too (`work_cap.MISSING`), never a job without
    the check."""

    async def before(vms: WorkVms) -> None:
        await guest(vms)
        await capped(vms, None).call(None, session(), "workvm_exec", run("make", cpus=4))

    world.run(before)

    async def after(vms: WorkVms) -> CallFailed:
        vms.deps.work_max_cpus = unreadable
        with pytest.raises(CallFailed) as caught:
            await vms.call(None, session(), "workvm_exec", run("make", sync="none"))
        return caught.value

    failed = world.run(after)
    assert (failed.error, failed.message) == ("unavailable", work_cap.MISSING)
    assert [vm.state for vm in live(world)] == ["running"]


def test_a_stopped_larger_vm_is_not_resumed_for_work(world: World) -> None:
    async def before(vms: WorkVms) -> None:
        await capped(vms, None).request(session(), {"cpus": 4})
        [row] = await records.live(vms.deps.db)
        assert await vms.stop(row, reason="idle")

    world.run(before)
    starts = len(world.calls)

    async def after(vms: WorkVms) -> CallFailed:
        with pytest.raises(CallFailed) as caught:
            await capped(vms).call(None, session(), "workvm_exec", run("make"))
        return caught.value

    assert world.run(after).error == "unavailable"
    [vm] = live(world)
    assert vm.state == "stopped"
    assert len(world.calls) == starts  # Lima was not asked to start it


def test_after_the_release_the_next_call_gets_one_core(world: World) -> None:
    world.run(lambda vms: capped(vms, None).request(session(), {"cpus": 4}))

    async def after(vms: WorkVms) -> dict[str, Any]:
        capped(vms)
        await vms.release(session(), {})
        return await vms.request(session(), {})

    assert world.run(after)["cpus"] == 1
    assert [vm.cpus for vm in live(world)] == [1]


# -- an unreadable cap and the rollback --------------------------------------------------------------------------------


def test_an_unreadable_cap_refuses_every_start_but_a_login_vm(world: World) -> None:
    """Without the hub's scopes the runner does not know which ones the cap spares: nothing it might cap starts, a login
    VM (no work VM of a session) still does."""

    async def body(vms: WorkVms) -> tuple[OperationFailed, CallFailed, OperationFailed, int]:
        vms.deps.work_max_cpus = unreadable
        vms.deps.default_cpus = lambda: 1
        with pytest.raises(OperationFailed) as request:
            await vms.request(session(), {})
        with pytest.raises(CallFailed) as call:
            await vms.call(None, session(), "workvm_exec", run("make", cpus=1))
        with pytest.raises(OperationFailed) as test_vm:
            await vms.obtain(session(), scope=RUN_SCOPE, cpus=4)
        return request.value, call.value, test_vm.value, vms.cores_for(LOGIN_SCOPE, 4)

    request, call, test_vm, login = world.run(body)
    assert (request.code, str(request.message)) == ("workvm_unavailable", work_cap.MISSING)
    assert (call.error, call.message) == ("unavailable", work_cap.MISSING)
    assert test_vm.code == "workvm_unavailable"
    assert login == 4
    assert any(line.startswith("runner.workvm decision_missing field=work_max_cpus") for line in world.logs)


def test_the_switch_off_brings_the_class_table_back(world: World) -> None:
    """The rollback is the one line of the switch: the device state names null, and the next request may be larger."""
    with pytest.raises(OperationFailed):
        world.run(lambda vms: capped(vms).request(session(), {"cpus": 4}))
    assert world.run(lambda vms: capped(vms, None).request(session(), {"cpus": 4}))["cpus"] == 4
