"""Dedicated Macs (docs/platform/spec/17-dedicated-mac.md sections 2, 3, 5 and 6) against a migrated store, doubles of
the box and the erase, the work VM's fake job helper and a fake guest: exclusive allocation, waiting when no Mac is
free, erase and verification before a box is handed out again, every release reason, the tool calls."""

from __future__ import annotations

import asyncio
import hashlib
import io
import json
import tarfile
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from agent_runner.errors import RunnerError
from agent_runner.github import snapshot
from agent_runner.mac import records
from agent_runner.mac.box import CONTROL_USER, SshControl, fingerprint
from agent_runner.mac.erase import Status
from agent_runner.mac.manager import (
    NO_MAC,
    NO_STOCK,
    PREPARE_FAILED,
    RELEASING,
    SET_UP,
    TIMEOUT,
    UNREADY,
    Macs,
    Settings,
)
from agent_runner.operations.extensions import OperationFailed
from agent_runner.store.migrate import migrate
from agent_runner.workvm.jobs import ShellResult
from agent_runner.workvm.manager import NO_CREDIT, CallFailed

from ..workvm.kit import CHILD, ORG, OWNER, SESSION, TASK, TASK_B, Job, pack_tar, session
from .kit import KEY_A, KEY_B, MacWorld
from .test_box import FakeProcess

PURPOSE = {"purpose": "Build the iOS app with Xcode"}


@pytest.fixture
def world(runner_dsn: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> MacWorld:
    assert migrate(runner_dsn).status == "applied"
    created = MacWorld(dsn=runner_dsn, tmp=tmp_path)

    async def guest_for(env: Any, local: Any) -> Any:
        return created.guest()

    monkeypatch.setattr(snapshot, "guest_for", guest_for)
    return created


async def ask(macs: Macs, params: dict[str, Any] | None = None, local: Any = None) -> dict[str, Any]:
    return await macs.request(local or session(), {**PURPOSE, **(params or {})}, triggered_by=ORG)


def on_the_box(world: MacWorld, name: str) -> str:
    """The fingerprint the operator reads on the box itself (`ssh-keygen -lf` of its host key)."""
    return fingerprint(world.boxes[name].host_key)


# -- request -----------------------------------------------------------------------------------------------------


def test_request_assigns_a_free_box_exclusively_with_its_own_account(world: MacWorld) -> None:
    world.add("mini-01")
    result = world.run(ask)
    assert result["created"] is True
    assert (result["state"], result["scope"], result["box"], result["model"], result["chip"]) == (
        "assigned",
        "task",
        "mini-01",
        "Mac mini (M6)",
        "Apple M6",
    )
    assert (result["cpus"], result["memory_gib"], result["disk_gib"]) == (10, 32, 1024)
    assert result["mac_id"].startswith("mac-")
    assert result["account"].startswith("agent-")
    assert result["until"] == "2026-11-23T14:00:00.000Z"  # 240 minutes after the start
    assert world.accounts == [("mini-01", result["account"])]
    assert world.box_rows()["mini-01"]["state"] == "assigned"
    [assigned] = world.states()
    assert (assigned["state"], assigned["box"], assigned["purpose"], assigned["runtime_ms"]) == (
        "assigned",
        "mini-01",
        PURPOSE["purpose"],
        0,
    )
    assert any(line.startswith(f"runner.mac assigned mac_id={result['mac_id']}") for line in world.logs)


def test_a_second_request_of_the_scope_returns_the_mac_and_extends_it(world: MacWorld) -> None:
    world.add("mini-01")
    world.add("mini-02")

    async def body(macs: Macs) -> tuple[dict[str, Any], dict[str, Any]]:
        first = await ask(macs, {"duration_minutes": 60})
        world.now += timedelta(minutes=50)
        return first, await ask(macs, {"duration_minutes": 120})

    first, second = world.run(body)
    assert second["created"] is False
    assert second["mac_id"] == first["mac_id"]
    assert (first["until"], second["until"]) == ("2026-11-23T11:00:00.000Z", "2026-11-23T12:50:00.000Z")
    assert world.box_rows()["mini-02"]["state"] == "free"


def test_two_tasks_never_get_the_same_box(world: MacWorld) -> None:
    world.add("mini-01")
    world.add("mini-02")
    world.on_sleep = lambda _world: asyncio.sleep(0.01)  # the second request really waits for the first
    world.settings = Settings(idle_seconds=600, queue_seconds=3600, lost_seconds=60)

    async def body(macs: Macs) -> list[dict[str, Any]]:
        return list(
            await asyncio.gather(
                ask(macs),
                ask(macs, local=session(task_id=TASK_B, session_id=CHILD)),
            )
        )

    first, second = world.run(body)
    assert {first["box"], second["box"]} == {"mini-01", "mini-02"}
    assert {row["state"] for row in world.box_rows().values()} == {"assigned"}


def test_session_scope_and_subagents_get_their_own_mac(world: MacWorld) -> None:
    world.add("mini-01")
    world.add("mini-02")

    async def body(macs: Macs) -> tuple[dict[str, Any], dict[str, Any]]:
        own = await ask(macs, {"scope": "session"})
        child = await ask(macs, {"scope": "task"}, session(CHILD, parent_id=SESSION))
        return own, child

    own, child = world.run(body)
    assert (own["scope"], child["scope"]) == ("session", "session")
    assert own["mac_id"] != child["mac_id"]


def test_without_stock_the_request_is_refused_at_once(world: MacWorld) -> None:
    with pytest.raises(OperationFailed) as caught:
        world.run(ask)
    assert (caught.value.code, caught.value.message) == ("workvm_unavailable", NO_STOCK)
    world.add("mini-01", state="retired")
    with pytest.raises(OperationFailed):
        world.run(ask)


def test_without_credit_no_new_mac(world: MacWorld) -> None:
    world.add("mini-01")
    world.exhausted.add(ORG)
    with pytest.raises(OperationFailed) as caught:
        world.run(ask)
    assert (caught.value.code, caught.value.message) == ("credit_exhausted", NO_CREDIT)


def test_the_request_waits_when_no_mac_is_free_and_announces_its_place(world: MacWorld) -> None:
    world.add("mini-01")

    async def body(macs: Macs) -> dict[str, Any]:
        held = await ask(macs)
        frees: list[int] = []

        async def release_later(current: MacWorld) -> None:
            frees.append(1)
            if len(frees) == 2:
                await macs.release(session(), {})
                await macs.erase_pass()
                await macs.ready("mini-01", on_the_box(world, "mini-01"))

        world.on_sleep = release_later
        waiting = await ask(macs, local=session(task_id=TASK_B, session_id=CHILD))
        assert waiting["mac_id"] != held["mac_id"]
        return waiting

    result = world.run(body)
    assert result["box"] == "mini-01"
    waiting = [body for body in world.states() if body["state"] == "waiting"]
    assert [(body["position"], body["reason"], body["box"], body["until"]) for body in waiting] == [
        (1, "all_assigned", None, None)
    ]
    assert world.sleeps == [5.0, 5.0]


def test_the_wait_reason_names_erasing_and_lost_boxes(world: MacWorld) -> None:
    world.add("mini-01", state="erasing")
    world.add("mini-02", state="failed")
    world.erasers["mdm"].script["mini-01"] = ["running"]

    async def body(macs: Macs) -> None:
        reasons = [await macs._wait_reason()]
        await records.set_box(macs.deps.db, (await records.box_named(macs.deps.db, "mini-01")).id, state="failed")  # type: ignore[union-attr]
        reasons.append(await macs._wait_reason())
        assert reasons == ["erasing", "no_stock"]

    world.run(body)


def test_a_wait_that_ends_without_a_mac_times_out_and_leaves_the_queue(world: MacWorld) -> None:
    world.add("mini-01")

    async def body(macs: Macs) -> None:
        await ask(macs)
        with pytest.raises(OperationFailed) as caught:
            await ask(macs, local=session(task_id=TASK_B, session_id=CHILD))
        assert (caught.value.code, caught.value.retryable, caught.value.message) == ("timeout", True, TIMEOUT)
        assert macs.queue == []

    world.run(body)
    last = world.states()[-1]
    assert (last["state"], last["reason"], last["box"]) == ("released", "timeout", None)


def test_a_request_while_the_mac_is_released_is_retried(world: MacWorld) -> None:
    world.add("mini-01")

    async def body(macs: Macs) -> None:
        result = await ask(macs)
        await records.set_mac(macs.deps.db, result["mac_id"], state="releasing")
        with pytest.raises(OperationFailed) as caught:
            await ask(macs)
        assert (caught.value.code, caught.value.message) == ("timeout", RELEASING)

    world.run(body)


def test_a_race_for_the_scope_is_a_retryable_timeout(world: MacWorld, monkeypatch: pytest.MonkeyPatch) -> None:
    world.add("mini-01")

    async def taken(_db: Any, _build: Any) -> Any:
        raise RunnerError("mac_exists")

    monkeypatch.setattr(records, "allocate", taken)
    with pytest.raises(OperationFailed) as caught:
        world.run(ask)
    assert (caught.value.code, caught.value.retryable) == ("timeout", True)


def test_a_box_that_cannot_be_prepared_is_erased(world: MacWorld) -> None:
    world.add("mini-01")
    world.account_error = OSError("ssh")
    with pytest.raises(OperationFailed) as caught:
        world.run(ask)
    assert (caught.value.code, caught.value.message) == ("upstream_error", PREPARE_FAILED)
    assert world.box_rows()["mini-01"]["state"] == "erasing"
    assert world.mac_rows()[0]["reason"] == "failed"
    assert any("prepare_failed" in line and "error=OSError" in line for line in world.logs)


# -- release, erase and verification -----------------------------------------------------------------------------


def test_release_erases_and_verifies_before_the_box_is_free_again(world: MacWorld) -> None:
    world.add("mini-01")

    async def body(macs: Macs) -> tuple[Any, ...]:
        first = await ask(macs)
        world.now += timedelta(seconds=90)
        released = await macs.release(session(), {})
        nothing = await macs.release(session(), {})
        before = world.box_rows()["mini-01"]["state"]
        await macs.erase_pass()
        waiting = world.box_rows()["mini-01"]
        ready = await macs.ready("mini-01", on_the_box(world, "mini-01"))
        second = await ask(macs, local=session(task_id=TASK_B, session_id=CHILD))
        return first, released, nothing, before, waiting, ready.state, second

    first, released, nothing, before, waiting, ready, second = world.run(body)
    assert released == {"released": True, "mac_id": first["mac_id"]}
    assert nothing == {"released": False}
    assert before == "erasing"
    problem = SET_UP.format(name="mini-01")
    assert (waiting["state"], waiting["problem"], waiting["host_key"]) == ("setup", problem, KEY_A)
    assert world.offers == [("mini-01", problem)]
    assert "runner.mac host_key_unconfirmed box=mini-01" in world.logs
    assert ready == "free"
    assert second["box"] == "mini-01"
    assert second["account"] != first["account"]
    assert world.erasers["mdm"].started == ["mini-01"]
    end = next(body for body in world.states() if body["state"] == "released")
    assert (end["reason"], end["runtime_ms"], end["ended_at"]) == ("released", 90000, "2026-11-23T10:01:30.000Z")
    row = world.box_rows()["mini-01"]
    assert row["host_key"] != KEY_A
    assert any(line.startswith("runner.mac erased box=mini-01 seconds=0") for line in world.logs)


def test_a_box_waiting_for_its_host_key_is_restored_under_the_new_method(world: MacWorld) -> None:
    world.add("mini-01", ecid=ECID)
    world.erasers["restore"].script = {"mini-01": ["running"]}

    async def body(macs: Macs) -> tuple[str, list[tuple[str, str | None]], str]:
        await macs.erase("mini-01")
        await macs.erase_pass()  # the MDM erase is done; the new key waits for its confirmation
        waiting = world.box_rows()["mini-01"]["state"]
        open_rows = erase_rows(world)  # its erase stays open until the check
        await macs.restore("mini-01")
        await macs.erase_pass()  # the restore's eraser answers, not the finished MDM erase
        return waiting, open_rows, world.box_rows()["mini-01"]["state"]

    assert world.run(body) == ("setup", [("mdm", None)], "erasing")
    assert world.erasers["restore"].started == ["mini-01"]
    assert erase_rows(world) == [("restore", None)]
    # the finished MDM erase was confirmed; the restore that continues its row is not, until its own source says so
    assert confirmed(world) == [(None, False)]


def test_a_new_mdm_erase_of_a_box_waiting_for_its_host_key_is_asked_again_at_ready(world: MacWorld) -> None:
    # The continued row of a new erase drops the confirmation of the finished one: `ready` asks the MDM about the new
    # erase that stopped on a Setup Assistant pane instead of checking the box as if it were set up.
    world.add("mini-01")

    async def body(macs: Macs) -> list[tuple[str, str | None]]:
        await macs.erase("mini-01")
        await macs.erase_pass()  # done and confirmed; the new key waits for its confirmation
        first = confirmed(world)
        world.erasers["mdm"].script = {"mini-01": ["setup"]}
        await macs.erase("mini-01")  # the operator erases it again; the MDM erase stops on a pane
        await macs.erase_pass()
        found = await macs.ready("mini-01", on_the_box(world, "mini-01"))
        assert first == [(None, True)]
        return [(found.state, found.problem)]

    assert world.run(body) == [("setup", "the MDM has not confirmed the erase yet: setup")]
    assert world.erasers["mdm"].started == ["mini-01", "mini-01"]
    assert confirmed(world) == [(None, False)]
    assert "runner.mac ready_refused box=mini-01" in world.logs


@pytest.mark.parametrize(
    ("change", "problem"),
    [
        ({"erase_really": False}, "host key unchanged; generation unchanged; accounts left: agent-"),
        ({"accounts": ["agentctl", "intruder"]}, "accounts left: intruder"),
        ({"workspace": True}, "/workspace left"),
        ({"helper": False}, "helper missing"),
        ({"screen_local": False}, "screen sharing not on loopback only"),
    ],
)
def test_a_box_that_was_not_erased_is_never_handed_out(world: MacWorld, change: dict[str, Any], problem: str) -> None:
    world.add("mini-01")
    if "erase_really" in change:
        world.erase_really = False

    async def body(macs: Macs) -> None:
        await ask(macs)
        await macs.release(session(), {})
        if "erase_really" not in change:

            async def leave_rest(current: MacWorld) -> None:
                return None

            original = world.erasers["mdm"].status

            async def status(box: Any) -> Any:
                found = await original(box)
                for key, value in change.items():
                    setattr(world.boxes["mini-01"], key, value)
                return found

            world.erasers["mdm"].status = status  # type: ignore[method-assign]
        await macs.erase_pass()
        if "erase_really" not in change:  # a new host key: the operator confirms it, then the rest is checked
            assert world.box_rows()["mini-01"]["state"] == "setup"
            assert (await macs.ready("mini-01", on_the_box(world, "mini-01"))).state == "failed"
        with pytest.raises(OperationFailed) as caught:
            await ask(macs, local=session(task_id=TASK_B, session_id=CHILD))
        assert caught.value.code == "timeout"

    world.run(body)
    row = world.box_rows()["mini-01"]
    assert row["state"] == "failed"
    assert row["problem"].startswith(problem)
    assert any(line == "runner.mac erase_failed box=mini-01" for line in world.logs)


def test_an_unreachable_box_after_the_erase_fails(world: MacWorld) -> None:
    world.add("mini-01", state="erasing")
    world.boxes["mini-01"].reachable = False
    world.run(lambda macs: macs.erase_pass())
    assert world.box_rows()["mini-01"]["problem"] == "not reachable after the erase (mac_unreachable)"


def test_a_host_key_is_pinned_only_from_the_fingerprint_the_operator_confirmed(world: MacWorld, tmp_path: Path) -> None:
    # The real `SshControl`; only `ssh-keyscan` and `ssh` are doubles at the process boundary.
    box = world.add("mini-01")  # free, KEY_A pinned
    real = "ssh-ed25519 " + "C" * 68  # the key the erased box shows on its own screen
    answered = ["ssh-ed25519 " + "D" * 68]  # what answers `ssh-keyscan` on the box's address
    spawned: list[str] = []
    spawn_error: list[Exception] = []

    async def run(argv: Any, timeout: float) -> tuple[int, str]:
        assert argv[0] == "ssh-keyscan"
        return 0, f"{box.host} {answered[0]}\n"

    async def spawn(argv: Any) -> Any:
        if spawn_error:
            raise spawn_error.pop()
        known = next(arg.split("=", 1)[1] for arg in argv if arg.startswith("UserKnownHostsFile="))
        spawned.append(Path(known).read_text())
        probe = {"generation": "0000bbbb-0000-0000-0000-000000000002", "accounts": [CONTROL_USER]}
        return FakeProcess(json.dumps({**probe, "workspace": False, "helper": True, "screen_local": True}).encode())

    control = SshControl(tmp_path / "mac", run, spawn)
    known_hosts = control.known_hosts(box)

    async def body(macs: Macs) -> list[tuple[str, str | None, str | None]]:
        macs.deps.control = control
        await macs.erase("mini-01")
        await macs.erase_pass()  # the erase is done, the new key is not confirmed
        seen = [_row(world)]
        assert not known_hosts.exists()
        seen.append(((await macs.ready("mini-01", fingerprint(real))).state, *_row(world)[1:]))
        answered[0] = real
        spawn_error.append(OSError("link down"))
        seen.append(((await macs.ready("mini-01", fingerprint(real))).state, *_row(world)[1:]))
        seen.append(((await macs.ready("mini-01", fingerprint(real))).state, *_row(world)[1:]))
        return seen

    seen = world.run(body)
    assert seen == [
        ("setup", SET_UP.format(name="mini-01"), KEY_A),
        ("failed", "host key does not match the confirmed fingerprint", KEY_A),
        ("failed", "not reachable after the erase (OSError)", KEY_A),
        ("free", None, real),
    ]
    assert spawned == [f"{box.host} {real}\n"]  # nothing went to the box before its key was the confirmed one
    assert known_hosts.read_text() == f"{box.host} {real}\n"


def _row(world: MacWorld) -> tuple[str, str | None, str | None]:
    row = world.box_rows()["mini-01"]
    return row["state"], row["problem"], row["host_key"]


def test_erase_states_running_failed_setup_and_broken_status(world: MacWorld) -> None:
    world.add("mini-01", state="erasing")
    world.add("mini-02", state="erasing", method="restore")
    world.add("mini-03", state="erasing")
    world.erasers["mdm"].script = {"mini-01": ["running", "failed"], "mini-03": ["running"]}
    world.erasers["restore"].script = {"mini-02": ["setup"]}

    async def body(macs: Macs) -> None:
        await macs.erase_pass()
        assert world.box_rows()["mini-01"]["state"] == "erasing"
        assert world.box_rows()["mini-02"]["state"] == "setup"
        await macs.erase_pass()
        world.erasers["mdm"].status_crash = RuntimeError("down")
        await macs.erase_pass()

    world.run(body)
    rows = world.box_rows()
    assert (rows["mini-01"]["state"], rows["mini-01"]["problem"]) == ("failed", "MDM refused")
    assert rows["mini-02"]["problem"] == SET_UP.format(name="mini-02")
    assert rows["mini-03"]["state"] == "erasing"
    assert "runner.mac erase_status_failed box=mini-03 error=RuntimeError" in world.logs
    assert "runner.mac setup_needed box=mini-02" in world.logs
    assert world.offers == [("mini-02", SET_UP.format(name="mini-02"))]


def test_a_screen_that_cannot_be_offered_is_logged(world: MacWorld) -> None:
    world.add("mini-01", state="erasing")
    world.erasers["mdm"].script = {"mini-01": ["setup"]}
    world.offer_error = RuntimeError("no VNC")
    world.run(lambda macs: macs.erase_pass())
    assert world.box_rows()["mini-01"]["state"] == "setup"
    assert "runner.mac screen_offer_failed box=mini-01 error=RuntimeError" in world.logs


# -- the owner's screen (ADR-325 section 4, `vnc.open` of kind `mac`) --------------------------------------------


def test_only_the_task_owner_gets_the_screen_of_an_assigned_mac(world: MacWorld) -> None:
    from types import SimpleNamespace  # noqa: PLC0415

    from agent_runner.mac.screen import mac_offer  # noqa: PLC0415
    from agent_runner.mac.service import install  # noqa: PLC0415

    world.add("mini-01")
    world.session_row(SESSION, TASK)
    context = SimpleNamespace()

    async def body(macs: Macs) -> None:
        owner = SimpleNamespace(context=context, user=OWNER)
        assert await mac_offer(owner, SESSION, 0.01) is None  # no Macs in this daemon yet
        install(context, macs)
        assert await mac_offer(owner, SESSION, 0.01) is None  # no Mac yet
        await ask(macs)
        assert await mac_offer(owner, SESSION, 0.01) is None  # no screen in this wiring
        macs.deps.screen_for = lambda box: ("screen", box.name)
        found = await mac_offer(owner, SESSION, 0.01)
        assert found is not None
        offer, watch = found
        assert (offer.kind, offer.target, offer.owner, offer.screen) == ("mac", SESSION, OWNER, ("screen", "mini-01"))
        assert await mac_offer(SimpleNamespace(context=context, user=ORG), SESSION, 0.01) is None  # not the owner
        assert await mac_offer(owner, CHILD, 0.01) is None  # a session this device does not know
        watcher = asyncio.ensure_future(watch())
        await asyncio.sleep(0.03)
        assert not offer.ended.is_set()
        await macs.release(session(), {})
        await asyncio.wait_for(watcher, 2)
        assert offer.ended.is_set()
        assert await mac_offer(owner, SESSION, 0.01) is None  # released

    world.run(body)


# -- the emergency path: DFU restore from the controller (ADR-325 section 6b) ------------------------------------

ECID = "0x1A2B3C4D5E6F"


def erase_rows(world: MacWorld) -> list[tuple[str, str | None]]:
    import psycopg  # noqa: PLC0415

    with psycopg.connect(world.dsn, autocommit=True) as conn:
        cursor = conn.execute("SELECT method, outcome FROM runner.mac_erase ORDER BY id")
        return [(str(method), outcome) for method, outcome in cursor.fetchall()]


def test_a_failed_mdm_erase_of_a_cabled_box_falls_back_to_the_dfu_restore(world: MacWorld) -> None:
    world.add("mini-01", ecid=ECID)
    world.add("mini-02", ecid=ECID.replace("1A", "2B"))
    world.add("mini-03")

    async def body(macs: Macs) -> list[str]:
        world.erasers["mdm"].fail_start = True
        await macs.erase("mini-01")  # the start fails: restore at once
        world.erasers["mdm"].fail_start = False
        world.erasers["mdm"].script = {"mini-02": ["failed"], "mini-03": ["failed"]}
        await macs.erase("mini-02")
        await macs.erase("mini-03")
        await macs.erase_pass()  # the restore of mini-01 is done; mini-02 falls back now
        assert world.box_rows()["mini-01"]["state"] == "setup"
        await macs.erase_pass()
        return [(await macs.ready(name, on_the_box(world, name))).state for name in ("mini-01", "mini-02")]

    assert world.run(body) == ["free", "free"]
    rows = world.box_rows()
    assert (rows["mini-03"]["state"], rows["mini-03"]["problem"]) == ("failed", "MDM refused")  # not cabled
    assert world.erasers["restore"].started == ["mini-01", "mini-02"]
    assert "runner.mac erase_fallback box=mini-01 method=restore" in world.logs
    assert erase_rows(world) == [("restore", "erased"), ("restore", "erased"), ("mdm", "failed")]


def test_a_fallback_restore_that_cannot_start_fails_the_box_with_both_reasons(world: MacWorld) -> None:
    world.add("mini-01", ecid=ECID)
    world.erasers["mdm"].fail_start = True
    world.erasers["restore"].fail_start = True
    world.run(lambda macs: macs.erase("mini-01"))
    assert world.box_rows()["mini-01"]["problem"] == "erase could not start; DFU restore: "


def test_restore_by_the_operator_or_the_device_request(world: MacWorld) -> None:
    world.add("mini-01", state="failed", ecid=ECID)
    world.add("mini-02", ecid=ECID.replace("1A", "2B"))
    world.add("mini-03", state="assigned", ecid=ECID.replace("1A", "3C"))
    world.add("mini-04")
    world.add("mini-05", ecid=ECID.replace("1A", "5E"))
    world.erasers["mdm"].script = {"mini-02": ["running"]}

    async def body(macs: Macs) -> None:
        assert (await macs.restore("mini-01")).state == "erasing"
        await macs.erase("mini-02")
        assert (await macs.restore("mini-02")).state == "erasing"  # takes over the running MDM erase
        for name, code in (
            ("nope", "mac_box_unknown"),
            ("mini-03", "mac_box_busy"),
            ("mini-04", "mac_restore_unavailable"),
        ):
            with pytest.raises(RunnerError) as caught:
                await macs.restore(name)
            assert caught.value.code == code
        await macs.erase("mini-05")
        world.erasers["restore"].fail_start = True
        assert (await macs.restore("mini-05")).state == "failed"
        await macs.erase_pass()
        rows = world.box_rows()
        assert (rows["mini-01"]["state"], rows["mini-02"]["state"]) == ("setup", "setup")  # new host keys to confirm

    world.run(body)
    assert world.erasers["restore"].started == ["mini-01", "mini-02", "mini-05"]
    assert world.box_rows()["mini-05"]["problem"] == "DFU restore: "
    assert "runner.mac restore_requested box=mini-01" in world.logs


def test_restore_needs_a_restore_eraser(world: MacWorld) -> None:
    world.add("mini-01", ecid=ECID)
    del world.erasers["restore"]

    async def body(macs: Macs) -> None:
        with pytest.raises(RunnerError) as caught:
            await macs.restore("mini-01")
        assert caught.value.code == "mac_restore_unavailable"
        world.erasers["mdm"].fail_start = True
        await macs.erase("mini-01")  # no fallback without a restore eraser

    world.run(body)
    assert world.box_rows()["mini-01"]["problem"] == "erase could not start"


def test_a_failed_status_without_detail_and_a_setup_with_detail(world: MacWorld) -> None:
    world.add("mini-01", state="erasing")
    world.add("mini-02", state="erasing")

    async def status(box: Any) -> Any:
        return Status("failed", "") if box.name == "mini-01" else Status("setup", "finish Setup Assistant")

    world.erasers["mdm"].status = status  # type: ignore[method-assign]
    world.run(lambda macs: macs.erase_pass())
    rows = world.box_rows()
    assert (rows["mini-01"]["problem"], rows["mini-02"]["problem"]) == ("erase failed", "finish Setup Assistant")


def test_an_erase_that_cannot_start_leaves_the_box_failed(world: MacWorld) -> None:
    world.add("mini-01")
    world.add("mini-02")

    async def body(macs: Macs) -> None:
        world.erasers["mdm"].fail_start = True
        await macs.erase("mini-01")
        world.erasers["mdm"].fail_start = False
        world.erasers["mdm"].crash = RuntimeError("no MDM")
        await macs.erase("mini-02")

    world.run(body)
    rows = world.box_rows()
    assert (rows["mini-01"]["state"], rows["mini-01"]["problem"]) == ("failed", "erase could not start")
    assert rows["mini-02"]["problem"] == "erase could not start (RuntimeError)"


def test_ready_erase_and_retire_by_the_operator(world: MacWorld) -> None:
    world.add("mini-01", state="setup")
    world.add("mini-02")

    async def body(macs: Macs) -> None:
        assert (await macs.ready("mini-01", on_the_box(world, "mini-01"))).state == "free"
        with pytest.raises(RunnerError) as caught:
            await macs.ready("mini-01", on_the_box(world, "mini-01"))
        assert caught.value.code == "mac_box_busy"
        for call in (macs.erase, macs.retire):
            with pytest.raises(RunnerError) as caught:
                await call("nope")
            assert caught.value.code == "mac_box_unknown"
        with pytest.raises(RunnerError) as caught:
            await macs.ready("nope", on_the_box(world, "mini-01"))
        assert caught.value.code == "mac_box_unknown"
        assert (await macs.erase("mini-02")).state == "erasing"
        with pytest.raises(RunnerError) as caught:
            await macs.erase("mini-02")
        assert caught.value.code == "mac_box_busy"
        with pytest.raises(RunnerError) as caught:
            await macs.retire("mini-02")
        assert caught.value.code == "mac_box_busy"
        assert (await macs.retire("mini-01")).state == "retired"

    world.run(body)


def confirmed(world: MacWorld) -> list[tuple[str | None, bool]]:
    import psycopg  # noqa: PLC0415

    with psycopg.connect(world.dsn, autocommit=True) as conn:
        cursor = conn.execute("SELECT outcome, confirmed_at IS NOT NULL FROM runner.mac_erase ORDER BY id")
        return [(outcome, bool(done)) for outcome, done in cursor.fetchall()]


def test_ready_frees_a_used_box_only_after_an_erase_confirmed_by_its_source(world: MacWorld) -> None:
    # ADR-325 section 7: the erase is confirmed by its source; what the box answers about itself never stands in for
    # it. Here the erase of the released box never starts, yet the box answers like a freshly set-up one.
    world.add("mini-01")
    refused = "no erase confirmed by its source since the last task: run agent-runner mac erase mini-01"

    async def body(macs: Macs) -> None:
        box = await records.box_named(macs.deps.db, "mini-01")
        assert box is not None
        assert await records.erased_since_use(macs.deps.db, box.id)  # never assigned
        await ask(macs)
        assert not await records.erased_since_use(macs.deps.db, box.id)  # held by a task
        world.erasers["mdm"].fail_start = True
        await macs.release(session(), {})
        world.boxes["mini-01"].erased()
        assert world.box_rows()["mini-01"]["problem"] == "erase could not start"
        # refused before the host key is looked at: even a fingerprint that does not match is not reported
        found = await macs.ready("mini-01", fingerprint(KEY_B))
        assert (found.state, found.problem, found.host_key) == ("failed", refused, KEY_A)
        found = await macs.ready("mini-01", on_the_box(world, "mini-01"))
        assert (found.state, found.problem, found.host_key) == ("failed", refused, KEY_A)
        with pytest.raises(OperationFailed) as caught:
            await ask(macs, local=session(task_id=TASK_B, session_id=CHILD))
        assert caught.value.code == "timeout"
        # the operator erases again; the MDM erase waits on a Setup Assistant pane: not confirmed before the click
        world.erasers["mdm"].fail_start = False
        world.erasers["mdm"].script = {"mini-01": ["setup"]}
        await macs.erase("mini-01")
        await macs.erase_pass()
        assert world.box_rows()["mini-01"]["state"] == "setup"
        found = await macs.ready("mini-01", on_the_box(world, "mini-01"))  # the MDM still reports the pane
        assert (found.state, found.problem) == ("setup", "the MDM has not confirmed the erase yet: setup")
        # after the click the MDM sees the box enroll again: `ready` asks it and records the confirmation; a check
        # that does not hold leaves the box failed, and checked again the confirmed erase still counts
        world.erasers["mdm"].script = {"mini-01": ["done"]}
        world.erase_really = False  # the box double is erased above; the MDM only reports it now
        world.boxes["mini-01"].helper = False
        assert (await macs.ready("mini-01", on_the_box(world, "mini-01"))).problem == "helper missing"
        world.boxes["mini-01"].helper = True
        assert (await macs.ready("mini-01", on_the_box(world, "mini-01"))).state == "free"
        assert await records.erased_since_use(macs.deps.db, box.id)

    world.run(body)
    assert confirmed(world) == [("failed", False), ("failed", True)]
    assert world.logs.count("runner.mac ready_refused box=mini-01") == 3
    assert sum(line.startswith("runner.mac erased box=mini-01") for line in world.logs) == 1


def test_ready_hands_a_confirmed_erase_with_a_pending_package_to_the_erase_pass(world: MacWorld) -> None:
    world.add("mini-01")
    original = world.erasers["mdm"].status

    async def pending(box: Any) -> Status:
        return Status("running", "installing the agent package", confirmed=True)

    async def body(macs: Macs) -> tuple[str, str, str]:
        await ask(macs)
        world.erasers["mdm"].script = {"mini-01": ["setup"]}
        await macs.release(session(), {})
        await macs.erase_pass()
        world.erasers["mdm"].status = pending  # type: ignore[method-assign]
        # enrolled again after the click, the package not yet there
        state = (await macs.ready("mini-01", on_the_box(world, "mini-01"))).state
        world.erasers["mdm"].status = original  # type: ignore[method-assign]
        world.erasers["mdm"].script = {"mini-01": ["done"]}
        await macs.erase_pass()  # the package is there; the new host key waits for the operator
        waiting = world.box_rows()["mini-01"]["state"]
        return state, waiting, (await macs.ready("mini-01", on_the_box(world, "mini-01"))).state

    assert world.run(body) == ("erasing", "setup", "free")
    assert confirmed(world) == [("erased", True)]
    assert "runner.mac erase_continued box=mini-01" in world.logs


def test_ready_hands_a_confirmed_erase_whose_package_failed_to_the_erase_pass(world: MacWorld) -> None:
    # After the click the MDM saw the box enroll again, but the agent package did not install: back to `erasing`,
    # where the erase pass fails the box (not cabled for DFU); its confirmed erase still counts at the next `ready`.
    world.add("mini-01")

    async def failed(box: Any) -> Status:
        return Status("failed", "the agent package did not install", confirmed=True)

    async def body(macs: Macs) -> tuple[str, tuple[str, str | None], str]:
        await ask(macs)
        world.erasers["mdm"].script = {"mini-01": ["setup"]}
        await macs.release(session(), {})
        await macs.erase_pass()
        world.erasers["mdm"].status = failed  # type: ignore[method-assign]
        state = (await macs.ready("mini-01", on_the_box(world, "mini-01"))).state
        await macs.erase_pass()
        row = world.box_rows()["mini-01"]
        world.boxes["mini-01"].erased()  # the operator installs the package by hand
        return state, (row["state"], row["problem"]), (await macs.ready("mini-01", on_the_box(world, "mini-01"))).state

    assert world.run(body) == ("erasing", ("failed", "the agent package did not install"), "free")
    assert confirmed(world) == [("failed", True)]
    assert "runner.mac erase_continued box=mini-01" in world.logs


def test_ready_after_a_restore_does_not_ask_again(world: MacWorld) -> None:
    world.add("mini-01", method="restore")

    async def body(macs: Macs) -> str:
        await ask(macs)
        world.erasers["restore"].script = {"mini-01": ["setup"]}  # restored (exit 0): confirmed, set up by hand
        await macs.release(session(), {})
        await macs.erase_pass()
        world.erasers["restore"].status_crash = RuntimeError("not asked")
        world.boxes["mini-01"].erased()
        return (await macs.ready("mini-01", on_the_box(world, "mini-01"))).state

    assert world.run(body) == "free"
    assert confirmed(world) == [("erased", True)]
    assert not any("erase_status_failed" in line for line in world.logs)


def test_ready_reports_what_the_mdm_answers_and_fails_when_it_cannot_ask(world: MacWorld) -> None:
    world.add("mini-01")

    async def body(macs: Macs) -> None:
        await ask(macs)
        world.erasers["mdm"].script = {"mini-01": ["setup"]}
        await macs.release(session(), {})
        await macs.erase_pass()
        world.boxes["mini-01"].erased()
        world.erasers["mdm"].script = {"mini-01": ["failed"]}  # e.g. the MDM cannot be reached: its answer is shown
        found = await macs.ready("mini-01", on_the_box(world, "mini-01"))
        assert (found.state, found.problem) == ("setup", "the MDM has not confirmed the erase yet: MDM refused")
        world.erasers["mdm"].status_crash = RuntimeError("down")  # a status that breaks fails the call
        with pytest.raises(RuntimeError):
            await macs.ready("mini-01", on_the_box(world, "mini-01"))
        assert world.box_rows()["mini-01"]["problem"] == "the MDM has not confirmed the erase yet: MDM refused"

    world.run(body)
    assert world.box_rows()["mini-01"]["state"] == "setup"
    assert confirmed(world) == [(None, False)]


def test_an_erase_confirmed_before_a_later_step_failed_still_counts(world: MacWorld) -> None:
    # e.g. the box enrolled again after `EraseDevice`, but the agent package did not install: the box is erased
    world.add("mini-01")

    async def status(box: Any) -> Status:
        return Status("failed", "the agent package did not install", confirmed=True)

    async def body(macs: Macs) -> tuple[str | None, str]:
        await ask(macs)
        await macs.release(session(), {})
        world.erasers["mdm"].status = status  # type: ignore[method-assign]
        await macs.erase_pass()
        problem = world.box_rows()["mini-01"]["problem"]
        world.boxes["mini-01"].erased()  # the operator installs the package by hand
        return problem, (await macs.ready("mini-01", on_the_box(world, "mini-01"))).state

    assert world.run(body) == ("the agent package did not install", "free")
    assert confirmed(world) == [("failed", True)]


def test_an_erase_confirmed_before_the_last_task_does_not_count(world: MacWorld) -> None:
    world.add("mini-01")

    async def body(macs: Macs) -> str | None:
        await ask(macs)
        await macs.release(session(), {})
        await macs.erase_pass()  # `done`: confirmed; the new host key waits for the operator
        assert (await macs.ready("mini-01", on_the_box(world, "mini-01"))).state == "free"
        world.now += timedelta(minutes=5)
        await ask(macs, local=session(task_id=TASK_B, session_id=CHILD))
        world.erasers["mdm"].fail_start = True
        await macs.release(session(task_id=TASK_B, session_id=CHILD), {})
        world.boxes["mini-01"].erased()
        return (await macs.ready("mini-01", on_the_box(world, "mini-01"))).state

    assert world.run(body) == "failed"
    assert confirmed(world) == [("erased", True), ("failed", False)]
    assert "runner.mac ready_refused box=mini-01" in world.logs


def test_an_operator_command_never_erases_a_box_a_task_booked_meanwhile(
    world: MacWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    # `mac erase` and `mac restore` run beside the daemon, whose allocation may book the box between their read and
    # their update: the box stays the task's, no erase is recorded and no eraser starts (ADR-325 section 6).
    world.add("mini-01", ecid=ECID)
    world.add("mini-02", ecid=ECID.replace("1A", "2B"))
    read = records.box_named
    bookings = iter([None, session(task_id=TASK_B, session_id=CHILD)])

    async def body(macs: Macs) -> list[tuple[str, str | None]]:
        async def read_then_book(db: Any, name: str) -> Any:
            box = await read(db, name)
            assert (await ask(macs, local=next(bookings)))["box"] == name
            return box

        monkeypatch.setattr(records, "box_named", read_then_book)
        refused = []
        for command, name in ((macs.erase, "mini-01"), (macs.restore, "mini-02")):
            with pytest.raises(RunnerError) as caught:
                await command(name)
            refused.append((caught.value.code, caught.value.name))
        return refused

    assert world.run(body) == [("mac_box_busy", "assigned"), ("mac_box_busy", "assigned")]
    assert {name: row["state"] for name, row in world.box_rows().items()} == {
        "mini-01": "assigned",
        "mini-02": "assigned",
    }
    assert [row["state"] for row in world.mac_rows()] == ["assigned", "assigned"]
    assert (world.erasers["mdm"].started, world.erasers["restore"].started) == ([], [])
    import psycopg  # noqa: PLC0415

    with psycopg.connect(world.dsn, autocommit=True) as conn:
        assert conn.execute("SELECT count(*) FROM runner.mac_erase").fetchone() == (0,)


# -- lifetime ----------------------------------------------------------------------------------------------------


def test_idle_expired_lost_and_credit_end_the_mac(world: MacWorld) -> None:
    for name in ("mini-01", "mini-02", "mini-03", "mini-04", "mini-05"):
        world.add(name)
    tasks = {
        "idle": "0193000a-0000-7000-8000-0000000000c1",
        "busy": "0193000a-0000-7000-8000-0000000000c2",
        "expired": "0193000a-0000-7000-8000-0000000000c3",
        "lost": "0193000a-0000-7000-8000-0000000000c4",
        "credit": "0193000a-0000-7000-8000-0000000000c5",
    }
    other_org = "0193000a-0000-7000-8000-0000000000cf"

    async def body(macs: Macs) -> list[list[str]]:
        made: dict[str, dict[str, Any]] = {}
        for name, task in tasks.items():
            local = session(task_id=task, session_id=task.replace("c", "d"))
            if name == "credit":
                from dataclasses import replace  # noqa: PLC0415

                local = replace(local, org_id=other_org)
            made[name] = await ask(macs, {"duration_minutes": 15 if name == "expired" else 240}, local)
        busy_box = made["busy"]["box"]
        world.helper.jobs["j-000000000001"] = Job(command="xcodebuild")  # running on every box double
        world.dead.add(made["lost"]["box"])
        ended = [await macs.idle_pass()]  # nothing yet; the lost box is counted from now
        world.now += timedelta(seconds=700)  # idle and lost, but a job runs on every box
        world.exhausted.add(other_org)
        ended.append(await macs.idle_pass())
        world.helper.jobs.clear()
        world.now += timedelta(seconds=300)  # 16 minutes: the 15-minute Mac expired
        ended.append(await macs.idle_pass())
        reasons = {row["id"]: row["reason"] for row in world.mac_rows()}
        assert {name: reasons[made[name]["mac_id"]] for name in made} == {
            "idle": "idle",
            "busy": "idle",
            "expired": "expired",
            "lost": "failed",
            "credit": "credit_exhausted",
        }
        assert busy_box
        return ended

    first, second, third = world.run(body)
    assert first == []
    assert len(second) == 2  # lost and credit
    assert len(third) == 3  # expired and both idle ones (the job ended)


def test_session_end_and_task_close_release_the_macs(world: MacWorld) -> None:
    world.add("mini-01")
    world.add("mini-02")
    world.add("mini-03")
    world.session_row(SESSION, TASK)
    world.session_row(CHILD, TASK, parent=SESSION)

    def by_box(made: dict[str, dict[str, Any]]) -> dict[str, tuple[str, str | None]]:
        rows = {row["id"]: (row["state"], row["reason"]) for row in world.mac_rows()}
        return {name: rows[result["mac_id"]] for name, result in made.items()}

    async def body(macs: Macs) -> None:
        made = {
            "task": await ask(macs),
            "child": await ask(macs, {"scope": "session"}, session(CHILD, parent_id=SESSION)),
            "other": await ask(macs, local=session(task_id=TASK_B, session_id="0193000a-0000-7000-8000-0000000000e1")),
        }
        await macs.session_ended(session(CHILD, parent_id=SESSION))
        assert by_box(made) == {
            "task": ("assigned", None),
            "child": ("released", "session_ended"),
            "other": ("assigned", None),
        }
        async with macs.deps.db.connection() as conn:
            await conn.execute("UPDATE runner.session SET state = 'stopped' WHERE id = %s", (CHILD,))
        await macs.session_ended(session())
        assert by_box(made)["task"] == ("released", "session_ended")
        assert await macs.close_task(TASK_B) == [made["other"]["mac_id"]]
        assert await macs.close_task(TASK_B) == []
        assert by_box(made)["other"] == ("released", "task_closed")

    world.run(body)


def test_a_task_mac_stays_while_another_session_of_the_task_is_active(world: MacWorld) -> None:
    world.add("mini-01")
    world.session_row(SESSION, TASK)
    world.session_row(CHILD, TASK, parent=SESSION)
    world.run(ask)
    world.run(lambda macs: macs.session_ended(session(CHILD, parent_id=SESSION)))
    assert world.mac_rows()[0]["state"] == "assigned"


def test_reconcile_after_a_restart(world: MacWorld) -> None:
    for name in ("mini-01", "mini-02", "mini-03", "mini-04", "mini-05"):
        world.add(name)
    world.session_row(SESSION, TASK)
    world.session_row(CHILD, TASK, parent=SESSION)
    gone_task = "0193000a-0000-7000-8000-0000000000f1"

    async def body(macs: Macs) -> None:
        kept_task = await ask(macs)
        kept_session = await ask(macs, {"scope": "session"}, session(CHILD, parent_id=SESSION))
        await ask(macs, local=session(task_id=gone_task, session_id="0193000a-0000-7000-8000-0000000000f2"))
        await ask(macs, {"scope": "session"}, session("0193000a-0000-7000-8000-0000000000f3", task_id=gone_task))
        cut = await ask(macs, local=session(task_id=TASK_B, session_id="0193000a-0000-7000-8000-0000000000f4"))
        await records.set_mac(macs.deps.db, cut["mac_id"], state="releasing")
        orphan = await records.box_named(macs.deps.db, "mini-05")
        assert orphan is not None
        world.add("mini-06", state="assigned")
        await Macs(macs.deps).reconcile()
        states = {row["id"]: (row["state"], row["reason"]) for row in world.mac_rows()}
        assert states[kept_task["mac_id"]] == ("assigned", None)
        assert states[kept_session["mac_id"]] == ("assigned", None)
        assert states[cut["mac_id"]] == ("released", "failed")

    world.run(body)
    rows = world.box_rows()
    assert rows["mini-06"]["state"] == "erasing"
    assert sorted(row["reason"] for row in world.mac_rows() if row["state"] == "released") == [
        "failed",
        "session_ended",
        "session_ended",
    ]


def test_an_event_that_cannot_be_written_is_logged(world: MacWorld) -> None:
    world.add("mini-01")
    world.emit_error = RuntimeError("outbox")
    world.run(ask)
    assert "runner.mac event_failed kind=mac.state error=RuntimeError" in world.logs


# -- tool calls --------------------------------------------------------------------------------------------------


def call(world: MacWorld, tool: str, arguments: dict[str, Any], *, prepare: bool = True) -> Any:
    if prepare and not world.boxes:
        world.add("mini-01")

    async def body(macs: Macs) -> Any:
        if prepare:
            await ask(macs)
        return await macs.call("env", session(), tool, arguments)

    return world.run(body)


def test_exec_mirrors_runs_as_the_account_and_records_the_run(world: MacWorld) -> None:
    world.workspace = {"app/main.swift": b"print(1)\n"}
    world.scripts["xcodebuild -version"] = (b"Xcode 27.0\n", "exited", 0)
    result = call(world, "workvm_exec", {"command": "xcodebuild -version", "wait_seconds": 5})
    assert (result["state"], result["exit_code"], result["output"]) == ("exited", 0, "Xcode 27.0\n")
    assert result["synced"] == {"files": 1, "bytes": 9, "deleted": 0}
    assert world.started[0]["cwd"] == "/workspace"
    runs = world.states("workvm.run")
    assert [run["state"] for run in runs] == ["running", "exited"]
    assert runs[0]["workvm_id"].startswith("mac-")
    # owner decision of 2026-12-12: the stored event carries no output, only its size and the command's program name
    assert all("output" not in run for run in runs)
    assert (runs[-1]["output_bytes"], runs[-1]["command"]) == (11, "xcodebuild")
    assert (runs[-1]["command_bytes"], runs[-1]["command_lines"]) == (19, 1)
    assert runs[-1]["command_sha256"] == hashlib.sha256(b"xcodebuild -version").hexdigest()


def test_exec_without_sync_and_a_start_that_fails(world: MacWorld) -> None:
    world.helper_fail["start"] = ShellResult(1, b"", False)
    with pytest.raises(CallFailed) as caught:
        call(world, "workvm_exec", {"command": "true", "sync": "none"})
    assert (caught.value.error, caught.value.message) == ("unavailable", UNREADY)


def test_output_kill_and_status(world: MacWorld) -> None:
    world.add("mini-01")

    async def body(macs: Macs) -> Any:
        await ask(macs)
        world.helper.jobs["j-00000000000a"] = Job(command="sleep 100")
        output = await macs.call("env", session(), "workvm_output", {"job_id": "j-00000000000a", "wait_seconds": 0})
        killed = await macs.call("env", session(), "workvm_kill", {"job_id": "j-00000000000a"})
        status = await macs.call("env", session(), "workvm_status", {})
        return output, killed, status

    output, killed, status = world.run(body)
    assert (output["state"], output["command"]) == ("running", "sleep 100")
    assert killed["state"] == "killed"
    assert status["mac"]["box"] == "mini-01"
    assert status["mac"]["state"] == "assigned"
    assert status["jobs"][0]["started_at"] == "2023-11-14T22:13:20.000Z"


def test_status_without_a_mac_and_with_an_unreadable_job_list(world: MacWorld) -> None:
    assert call(world, "workvm_status", {}, prepare=False) == {"mac": None, "jobs": []}
    world.helper_fail["list"] = ShellResult(0, b"not json", False)
    assert call(world, "workvm_status", {})["jobs"] == []


def test_status_of_a_mac_being_released(world: MacWorld) -> None:
    world.add("mini-01")

    async def body(macs: Macs) -> Any:
        made = await ask(macs)
        await records.set_mac(macs.deps.db, made["mac_id"], state="releasing")
        return await macs.call("env", session(), "workvm_status", {})

    status = world.run(body)
    assert (status["mac"]["state"], status["jobs"]) == ("releasing", [])


def test_calls_without_a_mac_or_on_a_mac_being_released(world: MacWorld) -> None:
    with pytest.raises(CallFailed) as caught:
        call(world, "workvm_exec", {"command": "true"}, prepare=False)
    assert (caught.value.error, caught.value.message) == ("not_found", NO_MAC)
    world.add("mini-01")

    async def body(macs: Macs) -> None:
        made = await ask(macs)
        await records.set_mac(macs.deps.db, made["mac_id"], state="releasing")
        with pytest.raises(CallFailed) as failed:
            await macs.call("env", session(), "workvm_kill", {"job_id": "j-00000000000a"})
        assert (failed.value.error, failed.value.message) == ("unavailable", RELEASING)

    world.run(body)


def test_a_subagent_uses_only_its_own_mac(world: MacWorld) -> None:
    world.add("mini-01")

    async def body(macs: Macs) -> Any:
        await ask(macs)
        return await macs.call("env", session(CHILD, parent_id=SESSION), "workvm_status", {})

    assert world.run(body) == {"mac": None, "jobs": []}


def test_unknown_job_and_unreachable_box(world: MacWorld) -> None:
    with pytest.raises(CallFailed) as caught:
        call(world, "workvm_output", {"job_id": "j-0000000000ff", "wait_seconds": 0})
    assert caught.value.error == "not_found"
    world.dead.add("mini-01")
    with pytest.raises(CallFailed) as caught:
        call(world, "workvm_output", {"job_id": "j-0000000000ff"})
    assert (caught.value.error, caught.value.message) == ("unavailable", UNREADY)


def test_sync_both_ways(world: MacWorld) -> None:
    world.workspace = {"app/a.txt": b"a", "b.txt": b"b"}
    pushed = call(world, "workvm_sync", {"direction": "to_vm", "path": "app"})
    assert (pushed["files"], pushed["path"], pushed["skipped"]) == (1, "app", 0)
    root, archive_bytes = world.helper.applied[-1]  # HOT-60: below /workspace/app, names relative to it
    with tarfile.open(fileobj=io.BytesIO(archive_bytes)) as archive:
        names = sorted(member.name for member in archive if member.isfile())
    assert (root, names) == ("app", [".workvm-deletions.json", "a.txt"])
    world.helper.pack = pack_tar({"build.log": b"ok"})
    world.events.clear()
    pulled = call(world, "workvm_sync", {"direction": "from_vm", "path": "build"})
    assert (pulled["files"], pulled["path"]) == (1, "build")
    assert world.imports[-1][0] == "build"
    with pytest.raises(CallFailed) as caught:
        call(world, "workvm_sync", {"direction": "from_vm"})
    assert caught.value.error == "params_invalid"


def test_sync_failures(world: MacWorld) -> None:
    world.workspace = {"a.txt": b"a"}
    world.helper_fail["apply"] = ShellResult(1, b"", False)
    with pytest.raises(CallFailed):
        call(world, "workvm_sync", {"direction": "to_vm"})
    world.helper_fail = {"pack": ShellResult(1, b"", False)}
    with pytest.raises(CallFailed):
        call(world, "workvm_sync", {"direction": "from_vm", "path": "x"})


def test_a_long_output_is_kept_as_a_log_and_runs_are_settled_at_release(world: MacWorld) -> None:
    captured: list[tuple[str, int]] = []

    async def capture(mac: Any, shell: Any, identity: Any, job_id: str, size: int) -> dict[str, Any]:
        captured.append((job_id, size))
        return {
            "object_id": "0193000a-0000-7000-8000-00000000aaaa",
            "bytes": size,
            "stored_bytes": size,
            "truncated": False,
        }

    world.capture = capture
    world.add("mini-01")
    world.scripts["make all"] = (b"x" * 70000, "exited", 0)
    world.scripts["sleep 999"] = (b"", "running", None)

    async def body(macs: Macs) -> None:
        await ask(macs)
        await macs.call("env", session(), "workvm_exec", {"command": "make all", "sync": "none"})
        await macs.call("env", session(), "workvm_exec", {"command": "sleep 999", "sync": "none"})
        await macs.release(session(), {})

    world.run(body)
    runs = world.states("workvm.run")
    assert [run["state"] for run in runs][-1] in ("lost", "exited")
    assert {run["state"] for run in runs} >= {"running", "exited", "lost"}
    assert [run.get("log") is not None for run in runs if run["state"] == "exited"] == [True]
    assert captured[0][1] == 70000


def test_a_capture_that_fails_records_the_run_without_log(world: MacWorld) -> None:
    async def capture(*_args: Any) -> dict[str, Any]:
        raise RuntimeError("cache full")

    world.capture = capture
    world.scripts["make all"] = (b"y" * 70000, "exited", 0)
    world.add("mini-01")

    async def body(macs: Macs) -> None:
        await ask(macs)
        await macs.call("env", session(), "workvm_exec", {"command": "make all", "sync": "none"})
        await macs.release(session(), {})

    world.run(body)
    final = [run for run in world.states("workvm.run") if run["state"] == "exited"]
    assert final
    assert "log" not in final[0]
    assert any("capture_failed" in line for line in world.logs)


def test_job_helper_answers_are_untrusted(world: MacWorld) -> None:
    world.add("mini-01")

    async def body(macs: Macs) -> None:
        await ask(macs)
        world.helper.jobs["j-00000000000b"] = Job(command="x")
        world.helper_fail["wait"] = ShellResult(0, json.dumps({"state": "bogus"}).encode() + b"\n", False)
        with pytest.raises(CallFailed) as caught:
            await macs.call("env", session(), "workvm_output", {"job_id": "j-00000000000b"})
        assert caught.value.error == "unavailable"

    world.run(body)


def test_an_unknown_job_label_comes_from_the_list(world: MacWorld) -> None:
    world.add("mini-01")

    async def body(macs: Macs) -> Any:
        await ask(macs)
        world.helper.jobs["j-00000000000c"] = Job(command="swift test", output=b"ok", state="exited", exit_code=0)
        return await macs.call("env", session(), "workvm_output", {"job_id": "j-00000000000c", "wait_seconds": 0})

    assert world.run(body)["command"] == "swift test"


def test_runs_are_settled_by_the_idle_pass_and_lost_with_a_dead_box(world: MacWorld) -> None:
    world.add("mini-01")
    world.scripts["sleep 999"] = (b"", "running", None)

    async def body(macs: Macs) -> None:
        await ask(macs)
        first = await macs.call("env", session(), "workvm_exec", {"command": "sleep 999", "sync": "none"})
        second = await macs.call("env", session(), "workvm_exec", {"command": "sleep 999", "sync": "none"})
        world.helper.jobs[first["job_id"]].state, world.helper.jobs[first["job_id"]].exit_code = "exited", 0
        assert await macs.idle_pass() == []  # the finished run is recorded, the running one stays open
        world.dead.add("mini-01")
        assert await macs.idle_pass() == []  # its box does not answer: counted as lost from now
        await macs.release(session(), {})
        assert second["state"] == "running"
        made = await records.for_scope(macs.deps.db, task_id=TASK, session_id=None)
        assert made is None
        released = world.mac_rows()[0]
        await macs.end(await records.mac(macs.deps.db, released["id"]), reason="idle")  # type: ignore[arg-type]

    world.run(body)
    states = [run["state"] for run in world.states("workvm.run")]
    assert states == ["running", "running", "exited", "lost"]
    assert [row["reason"] for row in world.mac_rows()] == ["released"]


def test_a_release_waits_for_a_slow_log_capture(world: MacWorld) -> None:
    async def capture(*_args: Any) -> dict[str, Any]:
        await asyncio.sleep(0.05)
        return {"object_id": "0193000a-0000-7000-8000-00000000aaab", "bytes": 1, "stored_bytes": 1, "truncated": False}

    world.capture = capture
    world.add("mini-01")
    world.scripts["make all"] = (b"z" * 70000, "exited", 0)

    async def body(macs: Macs) -> None:
        await ask(macs)
        await macs.call("env", session(), "workvm_exec", {"command": "make all", "sync": "none"})
        assert macs.captures
        await macs.release(session(), {})

    world.run(body)
    final = [run for run in world.states("workvm.run") if run["state"] == "exited"]
    assert final[0]["log"]["object_id"].endswith("aaab")


def test_a_label_among_several_jobs_and_a_mirror_without_changes(world: MacWorld) -> None:
    world.add("mini-01")
    world.workspace = {"a.txt": b"a"}

    async def body(macs: Macs) -> tuple[Any, ...]:
        await ask(macs)
        world.helper.jobs["j-00000000000d"] = Job(command="first", state="exited", exit_code=0)
        world.helper.jobs["j-00000000000e"] = Job(command="second", state="exited", exit_code=0)
        label = await macs.call("env", session(), "workvm_output", {"job_id": "j-00000000000e", "wait_seconds": 0})
        once = await macs.call("env", session(), "workvm_sync", {"direction": "to_vm"})
        twice = await macs.call("env", session(), "workvm_sync", {"direction": "to_vm"})
        world.helper.pack = pack_tar({"out.txt": b"o"})
        pulled = await macs.call("env", session(), "workvm_sync", {"direction": "from_vm", "path": "out"})
        return label, once, twice, pulled

    label, once, twice, pulled = world.run(body)
    assert label["command"] == "second"
    assert (once["files"], twice["files"]) == (1, 0)
    assert pulled["files"] == 1


def test_from_vm_into_a_directory_the_workspace_does_not_have(world: MacWorld) -> None:
    from agent_runner.guestlink.errors import GuestRefused  # noqa: PLC0415

    world.add("mini-01")
    world.helper.pack = pack_tar({"report.txt": b"r"})

    async def body(macs: Macs) -> Any:
        await ask(macs)
        world.export_error = GuestRefused("files", 404, "not_found")
        return await macs.call("env", session(), "workvm_sync", {"direction": "from_vm", "path": "new"})

    assert world.run(body)["files"] == 1


def test_the_defaults_of_the_dependencies() -> None:
    from agent_runner.mac.manager import Deps, _never, _no_emit  # noqa: PLC0415

    assert asyncio.run(_no_emit(None, "mac.state", {})) is None  # type: ignore[arg-type]
    assert _never(ORG) is False
    factory: Any = Deps.__dataclass_fields__["exhausted"].default_factory
    assert factory() is _never


def test_allocate_refuses_a_second_live_mac_of_the_task(world: MacWorld) -> None:
    from dataclasses import replace  # noqa: PLC0415

    world.add("mini-01")
    world.add("mini-02")

    async def body(macs: Macs) -> None:
        made = await ask(macs)
        held = await records.mac(macs.deps.db, made["mac_id"])
        assert held is not None
        with pytest.raises(RunnerError) as caught:
            await records.allocate(macs.deps.db, lambda box: replace(held, id="mac-0000ffff", box_id=box.id))
        assert caught.value.code == "mac_exists"

    world.run(body)
    assert world.box_rows()["mini-02"]["state"] == "free"


def test_close_task_leaves_the_macs_of_other_tasks(world: MacWorld) -> None:
    world.add("mini-01")
    world.run(ask)
    assert world.run(lambda macs: macs.close_task(TASK_B)) == []
    assert world.mac_rows()[0]["state"] == "assigned"


def pack_names(data: bytes) -> list[str]:
    with tarfile.open(fileobj=io.BytesIO(data)) as archive:
        return archive.getnames()
