"""U-RUN-sessions: start of a main session (05-runner.md section 6.1 steps 1-5, 10.1-10.3; 03-api.md sections 6.1, 7.1).

Real store, real sync runtime and verified logs of the RUN-03 rig, fake guest and fake VMs (`kit.py`). Every guest
request is validated against `contracts/guest/`, every outbox item against `contracts/outbox/` when it is pushed to
the rig's hub.
"""

from __future__ import annotations

import asyncio
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from psycopg_pool import PoolTimeout

from agent_guest import harness as guest_harness
from agent_guest.schema import SchemaSet
from agent_runner.credentials.cache import _store
from agent_runner.crypto.log import verify
from agent_runner.crypto.log.vectors import W1, LogBuilder, pid, sig_pk
from agent_runner.errors import RunnerError
from agent_runner.guestlink.errors import GuestProtocolError, GuestRefused, GuestUnreachable
from agent_runner.inbox.pull import inbox_for
from agent_runner.model import access, ordered
from agent_runner.orgs.db import session
from agent_runner.orgs.keys import store_scope_key
from agent_runner.queries import refetch
from agent_runner.sessions import desired as desired_module
from agent_runner.sessions import failure, harness, records
from agent_runner.sessions import start as start_module
from agent_runner.sessions.extensions import InitialPrompt
from agent_runner.sessions.start import Starter, StartTimer
from agent_runner.vm.named import NamedVm

from ..credentials.kit import ck, github_body, make_record
from ..reconcile.rig import Rig, World, seal, standard_world
from .kit import CLAUDE, KEY, ORG, OTHER_VM, OWNER, TASK, VM_MISSING, WG, Kit, deciding, desired, kit, session_id, wire

CONTRACTS = Path(__file__).resolve().parents[4] / "contracts"
SCHEMAS = SchemaSet(CONTRACTS)


def profile_world() -> World:
    """Org `a` with profile events of the org, the default workgroup, alice and the task."""
    world = standard_world()
    org = next(iter(world.orgs.values()))
    world.add_event(org.org, 1, seal(org, "alice", "org.profile", scope="org", label="op", body={"name": "Acme\nInc"}))
    world.add_event(
        org.org, 2, seal(org, "alice", "wg.profile", scope="org", label="wp", wg=WG, body={"name": "Default"})
    )
    world.add_event(
        org.org,
        3,
        seal(org, "alice", "member.profile", scope="org", label="mp", ref=OWNER, body={"display_name": "Alice A."}),
    )
    world.add_event(WG, 1, seal(org, "alice", "task.meta", label="tm", task=TASK, body={"title": "Fix `it`"}))
    return world


def run(rig: Rig, body: Any, world: World | None = None) -> None:
    async def main() -> None:
        async with rig.env(world or standard_world()) as env:
            await body(env)

    asyncio.run(main())


def call(found: Kit, name: str) -> Any:
    return next(value for call_name, value in found.guest.calls if call_name == name)


# -- happy path ---------------------------------------------------------------------------------------------------


def test_start_runs_steps_one_to_five_with_transitions_and_contract_requests(rig: Rig) -> None:
    async def body(env: Any) -> None:
        prompt = InitialPrompt(prompt_id="01930006-0000-7000-8000-000000000001", text="What is 2+2?")

        async def refresh() -> None:
            inbox = inbox_for(env.context)
            assert inbox is not None
            await inbox.pull_all()

        found = await kit(env, prompt=prompt, refresh=refresh)
        starter = Starter(found.session_env)
        report = await starter.start(desired())
        assert report.started
        assert report.path == "clone"
        assert report.reason is None
        sid = session_id()
        assert await found.transitions(sid) == [
            ("vm_assigning", None),
            ("vm_ready", None),
            ("sandbox_ready", None),
            ("agent_starting", None),
        ]
        bodies = await found.of_kind("session_transition")
        assert all(b["at"] == "2026-11-21T12:00:00.000Z" for b in bodies)
        # ADR-075: the VM rides on every transition from `vm_ready` on
        assert "vm_id" not in bodies[0]
        assert {b["vm_id"] for b in bodies[1:]} == {"vm-00000001"}
        assert "model_access" not in bodies[1]
        # the version of the program that runs, from the step on that records the program
        assert "agent_version" not in bodies[1]
        assert {b["agent_version"] for b in bodies[2:]} == {CLAUDE}
        assert bodies[2]["model_access"] == "platform"
        assert bodies[2]["model_id"] == "deepseek/deepseek-v4.1-flash-1017"
        assert found.guest.names() == ["health", "create_session", "put_credential"]
        request = call(found, "create_session")
        assert SCHEMAS.errors("guest/sessions-create.request.json", request) == []
        assert request["initial_prompt"] == {"prompt_id": prompt.prompt_id, "text": prompt.text}
        assert request["limits"] == {
            "memory_max": 4 * 1024**3,
            "cpu_quota": 200,
            "tasks_max": 256,
            "runtime_max_sec": 28800,
        }
        assert request["model"]["env"]["ANTHROPIC_MODEL"] == "deepseek/deepseek-v4.1-flash-1017"
        expected = harness.context_markdown(  # the kit's VM has no golden record: the lines of an older guest
            org=(ORG, "Acme Inc"),
            workgroup=(WG, "Default", True),
            task=(TASK, "Fix 'it'"),
            owner="Alice A.",
            rights="write",
            limits=(None, None, None, None),  # the kit's hub sends no limits: unknown
        )
        assert request["harness"]["context_markdown"] == expected
        sid_cred, credential = call(found, "put_credential")
        assert sid_cred == sid
        assert SCHEMAS.errors("guest/session-credential.request.json", credential) == []
        assert credential["auth_value"] == "Bearer " + KEY
        local = await found.stored(sid)
        assert (local.state, local.vm_id, local.model_access, local.owner_id) == (
            "agent_starting",
            "vm-00000001",
            "platform",
            OWNER,
        )
        assert found.vms.touched == ["vm-00000001"]
        assert found.first_prompts == [sid]
        # measurements: every step marked, a log line per step with the path
        assert isinstance(report.timer, StartTimer)
        assert set(report.timer.marks) == {"vm", "vm_ready", "model", "sandbox", "agent_starting"}
        assert any(f"start_step session_id={sid} step=vm path=clone" in line for line in found.lines)
        # pushing validates every item against the contracts (rig asserts no violation)
        await env.sync.pusher.drain()
        assert [item["item_kind"] for item in env.hub.items()].count("session_transition") == 4

    run(rig, body, profile_world())


def test_a_start_takes_the_vm_the_hub_named_and_no_other(rig: Rig) -> None:
    """Rule E-110: the VM of the order, whatever VM the parent, the previous session or the workgroup already has."""

    async def body(env: Any) -> None:
        found = await kit(env)
        starter = Starter(found.session_env)
        assert (await starter.start(desired())).started
        first = (await found.stored(session_id())).vm_id
        assert found.vms.calls == [{"session_id": session_id(), "vm": first}]
        assert found.vms.tasks == [desired().task_id]
        # a VM runs and the previous session was on it: the order names another one
        assert (await starter.start(desired(2, vm=OTHER_VM, resume_from=session_id()))).started
        assert found.vms.calls[-1] == {"session_id": session_id(2), "vm": OTHER_VM.id}
        assert (await found.stored(session_id(2))).vm_id == OTHER_VM.id
        # a child whose parent is there: the order names the first one again, which exists by now
        assert first is not None
        child = desired(3, depth=1, parent_session_id=session_id(2), vm=NamedVm(first))
        assert (await starter.start(child)).started
        assert (await found.stored(session_id(3))).vm_id == first
        # ADR-112: a new VM of a test workgroup's session is its task's alone
        tested = replace(desired(5), vm_dedicated=True)
        assert (await starter.start(tested)).started
        assert found.vms.calls[-1]["dedicated"] == tested.task_id

    run(rig, body)


def test_a_start_without_a_named_vm_is_refused_once_and_the_hub_learns_why(rig: Rig) -> None:
    """ADR-820 section 4, and the mix of this runner with a hub that names no VM yet: the entry of such a hub has the
    fields for older runners only. The running VM of the workgroup is not taken, nothing is tried again on the device,
    and the failure tells the hub the decision it left out; the hub's next attempt is a session of its own."""

    async def body(env: Any) -> None:
        found = await kit(env)
        starter = Starter(found.session_env)
        assert (await starter.start(desired())).started
        older = {key: value for key, value in wire(desired(2)).items() if key != "vm"}
        older.update(vm_id_pref="vm-00000001", vm_cpus=4)
        listed = desired_module.parse({**older, "session_vm_order": ["vm-00000001"]})
        found.vms.calls.clear()
        report = await starter.start(listed)
        assert (report.started, report.reason) == (False, "vm_start_failed")
        assert found.vms.calls == [{"session_id": session_id(2), "vm": None}]
        assert found.guest.names().count("create_session") == 1  # the first session's
        assert (await found.stored(session_id(2))).vm_id is None
        assert await found.transitions(session_id(2)) == [("vm_assigning", None), ("failed", "vm_start_failed")]
        statuses = [item for header, item in await found.pushed_events() if header["kind"] == "session.status"]
        [failed] = [item for item in statuses if item["state"] == "failed"]
        assert failed["details"] == VM_MISSING
        # listed again, the ended session is not started a second time
        again = await starter.start(listed)
        assert (again.started, again.reason) == (False, "known")
        assert len(found.vms.calls) == 1

    run(rig, body)


@pytest.mark.parametrize(
    ("error", "reason", "details"),
    [
        (RunnerError("capacity_exhausted", "memory"), "capacity_exhausted", {"capacity": "memory"}),
        (RunnerError("vm_start_failed", "instance_missing"), "vm_start_failed", {"vm_fault": "instance_missing"}),
        (RunnerError("vm_set_aside", "named"), "vm_set_aside", {"vm_fault": "named"}),
    ],
)
def test_a_start_whose_named_vm_cannot_be_used_is_neither_held_nor_tried_again(
    rig: Rig, error: RunnerError, reason: str, details: dict[str, str]
) -> None:
    async def body(env: Any) -> None:
        found = await kit(env)
        found.vms.error = error
        report = await Starter(found.session_env).start(desired())
        assert (report.started, report.reason) == (False, reason)
        assert len(found.vms.calls) == 1
        assert found.guest.names() == []
        assert (await found.stored(session_id())).state == "failed"
        [failed] = [
            item
            for header, item in await found.pushed_events()
            if header["kind"] == "session.status" and item["state"] == "failed"
        ]
        assert details.items() <= failed["details"].items()
        log = "\n".join(found.lines)
        assert "deferred" not in log

    run(rig, body)


def test_a_known_session_is_never_started_twice(rig: Rig) -> None:
    async def body(env: Any) -> None:
        found = await kit(env)
        starter = Starter(found.session_env)
        assert (await starter.start(desired())).started
        again = await starter.start(desired())
        assert (again.started, again.reason) == (False, "known")
        assert found.guest.names().count("create_session") == 1

    run(rig, body)


def test_missing_names_show_unknown_and_a_refresh_failure_does_not_stop_the_start(rig: Rig) -> None:
    async def body(env: Any) -> None:
        async def broken() -> None:
            raise RuntimeError("pull")

        found = await kit(env, refresh=broken)
        report = await Starter(found.session_env).start(desired(model_id_pref="deepseek/deepseek-v4-pro"))
        assert report.started
        request = call(found, "create_session")
        assert "initial_prompt" not in request
        assert request["model"]["model_id"] == "deepseek/deepseek-v4-pro"
        markdown = request["harness"]["context_markdown"]
        assert "- Organization: unknown" in markdown
        assert "- Task owner: unknown" in markdown

    run(rig, body)


def test_a_reopened_task_this_device_wiped_takes_its_title_from_the_hub(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR-776 section 2 step 4: a session of a task this device wiped and that was reopened takes the task's title the
    hub sends again (`queries.refetch.latest_name`, covered in `test_refetch.py`), only while the device keeps no
    `task.meta` of it since; a failing hub never stops the start."""

    async def body(env: Any) -> None:
        asked: list[tuple[str, str, str, str]] = []
        answers: list[str | Exception | None] = ["Fix the login", RuntimeError("hub"), None]

        async def latest_name(_context: Any, *, org_id: str, wg_id: str, task_id: str, kind: str) -> str | None:
            asked.append((org_id, wg_id, task_id, kind))
            answer = answers.pop(0)
            if isinstance(answer, Exception):
                raise answer
            return answer

        monkeypatch.setattr(refetch, "latest_name", latest_name)
        found = await kit(env)
        starter = Starter(found.session_env)
        for n in (1, 2, 3):
            assert (await starter.start(desired(n))).started
        markdowns = [
            value["harness"]["context_markdown"] for name, value in found.guest.calls if name == "create_session"
        ]
        assert "Fix the login" in markdowns[0]
        assert all("Fix the login" not in markdown for markdown in markdowns[1:])
        assert asked == [(ORG, WG, TASK, refetch.TITLE)] * 3
        # a task.meta kept since (here one that does not open): the hub is not asked
        async with env.pool.connection() as conn:
            await conn.execute(
                "INSERT INTO runner.profile_event (kind, org_id, scope_id, object_id, event_id, ts, author_sig, sealed)"
                " VALUES ('task.meta', %s, %s, %s, %s, '2026-11-21T12:00:00.000Z', 'x', '{}')",
                (ORG, WG, TASK, "01930006-0000-7000-8000-000000000009"),
            )
        assert (await starter.start(desired(4))).started
        assert len(asked) == 3

    run(rig, body)


def test_budget_of_the_org_goes_into_the_credential(rig: Rig) -> None:
    async def body(env: Any) -> None:
        state = {"platform_budget": {"usd_per_org_day": 4.0, "spent_today_by_org": {ORG: 1.25}}}
        found = await kit(env, desired_state=state)
        assert (await Starter(found.session_env).start(desired())).started
        _sid, credential = call(found, "put_credential")
        assert credential["budget"] == {"usd_per_day": 4.0, "spent_usd": 1.25}

    run(rig, body)


# -- failure reasons ------------------------------------------------------------------------------------------------


async def _fails(found: Kit, expected: str, item: Any = None) -> list[tuple[str, str | None]]:
    report = await Starter(found.session_env).start(item or desired())
    assert (report.started, report.reason) == (False, expected)
    sid = (item or desired()).session_id
    found_transitions = await found.transitions(sid)
    assert found_transitions[-1] == ("failed", expected)
    local = await found.stored(sid)
    assert local.state == "failed"
    assert local.ended_at is not None
    assert any(f"start_failed session_id={sid} reason={expected}" in line for line in found.lines)
    await found.env.sync.pusher.drain()
    return found_transitions


@pytest.mark.parametrize(
    ("error", "reason"),
    [
        (RunnerError("vm_start_failed"), "vm_start_failed"),
        (RunnerError("capacity_exhausted"), "capacity_exhausted"),
        (RunnerError("vm_exists"), "vm_start_failed"),
        (OSError("boom"), "vm_start_failed"),
    ],
)
def test_vm_failures(rig: Rig, error: Exception, reason: str) -> None:
    async def body(env: Any) -> None:
        found = await kit(env)
        found.vms.error = error
        assert await _fails(found, reason) == [("vm_assigning", None), ("failed", reason)]
        assert found.guest.calls == []

    run(rig, body)


def test_a_capacity_refusal_names_the_resource(rig: Rig) -> None:
    """2026-12-15: a subagent refused for the disk ended as a bare `failed`. The failure names the step and the refused
    resource (`details` of its `session.status` event and the fact line)."""

    async def body(env: Any) -> None:
        found = await kit(env)
        found.vms.error = RunnerError("capacity_exhausted", "disk")
        await _fails(found, "capacity_exhausted")
        sid = desired().session_id
        line = f"start_failed session_id={sid} reason=capacity_exhausted step=vm capacity=disk"
        assert any(line in text for text in found.lines)

    run(rig, body)


def test_the_details_of_a_capacity_refusal() -> None:
    details = failure.vm_details("capacity_exhausted", "disk")
    assert details == {
        "step": "vm",
        "capacity": "disk",
        "cause": "The device had no disk space for its VM (capacity_exhausted, disk).",
    }
    assert failure.vm_details("vm_start_failed", None) is None
    unknown = failure.vm_details("capacity_exhausted", None)
    assert unknown is not None
    assert unknown["capacity"] == "unknown"


def test_the_details_of_a_model_the_golden_does_not_know_stay_within_the_bound() -> None:
    """decisions/CLI-355.md decision 9, amendment: the details of a required model the VM's golden does not know name
    the step and the guest change; every text stays within the bound of the `session.status` details (256 printable
    ASCII characters), also for the longest model ID (128) and change name (64) the hub's contracts allow."""
    short = failure.model_details("claude-opus-5-6", "CLI-355-default-models")
    assert short == {
        "step": "model",
        "model_guest_change": "CLI-355-default-models",
        "cause": (
            "The agent program of this VM's golden does not know the model claude-opus-5-6: it needs the guest change"
            " CLI-355-default-models (decisions/CLI-355.md decision 9)."
        ),
    }
    long = failure.model_details("m" * 128, "C" * 64)
    assert long["model_guest_change"] == "C" * 64
    for value in long.values():
        assert isinstance(value, str)
        assert len(value) <= failure.TEXT_MAX
        assert all(" " <= char <= "~" for char in value)
    assert str(long["cause"]).startswith("The agent program of this VM's golden does not know the model mmm")
    assert start_module._unknown_model("m" * 128, "C" * 64).details == long


@pytest.mark.parametrize(
    ("setup", "reason"),
    [
        (lambda k: k.guest.fail.__setitem__("health", GuestUnreachable("health")), "guest_unreachable"),
        (lambda k: setattr(k.guest, "wg_id", "01930002-0000-7000-8000-0000000000ff"), "guest_unreachable"),
        (lambda k: setattr(k.guest, "state", "unassigned"), "guest_unreachable"),
        (lambda k: setattr(k.guest, "org_id", None), "guest_unreachable"),
        (lambda k: setattr(k.vms, "client_error", RunnerError("vm_token_invalid")), "guest_unreachable"),
    ],
)
def test_guest_not_ready_fails_with_guest_unreachable(rig: Rig, setup: Any, reason: str) -> None:
    async def body(env: Any) -> None:
        found = await kit(env)
        setup(found)
        assert await _fails(found, reason) == [("vm_assigning", None), ("failed", reason)]
        assert "create_session" not in found.guest.names()

    run(rig, body)


@pytest.mark.parametrize(
    ("options", "item"),
    [
        ({"key": None}, None),  # platform device without OPENROUTER_KEY_FILE
        ({"device_kind": "org"}, None),  # org device: no platform key at all
        ({}, desired(model_access_pref="subscription")),  # explicit preference without its strategy
        ({}, desired(model_access_pref="api_key")),
    ],
)
def test_no_model_access_fails_with_model_access_unavailable(rig: Rig, options: dict[str, Any], item: Any) -> None:
    async def body(env: Any) -> None:
        found = await kit(env, **options)
        transitions = await _fails(found, "model_access_unavailable", item)
        assert transitions == [("vm_assigning", None), ("vm_ready", None), ("failed", "model_access_unavailable")]
        assert "create_session" not in found.guest.names()

    run(rig, body)


def unanswered_claims(monkeypatch: pytest.MonkeyPatch, times: int) -> list[str]:
    """`ordered.resolve` raises `ClaimUnanswered` `times` times (the hub did not answer the claim of a start outside
    Anthropic, ADR-775 section 3), then resolves as usual; the sessions it was asked for."""
    real = ordered.resolve
    asked: list[str] = []

    async def resolve(env: Any, wanted: Any) -> Any:
        asked.append(wanted.session_id)
        if len(asked) <= times:
            raise access.ClaimUnanswered
        return await real(env, wanted)

    monkeypatch.setattr(ordered, "resolve", resolve)
    monkeypatch.setattr(start_module, "CLAIM_PAUSE_S", 0.0)
    return asked


def test_a_start_whose_claim_the_hub_did_not_answer_is_taken_up_again(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def body(env: Any) -> None:
        found = await kit(env)
        asked = unanswered_claims(monkeypatch, start_module.CLAIM_ATTEMPTS - 1)
        report = await Starter(found.session_env).start(desired())
        assert report.started
        assert len(asked) == start_module.CLAIM_ATTEMPTS
        deferred = [line for line in found.lines if "reason=claim_unanswered" in line]
        assert len(deferred) == start_module.CLAIM_ATTEMPTS - 1
        assert "create_session" in found.guest.names()

    run(rig, body)


def test_a_start_whose_claim_stays_unanswered_fails_without_any_access(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def body(env: Any) -> None:
        found = await kit(env)
        unanswered_claims(monkeypatch, start_module.CLAIM_ATTEMPTS)
        await _fails(found, "model_access_unavailable")
        assert "create_session" not in found.guest.names()  # nothing started outside Anthropic on a guess

    run(rig, body)


@pytest.mark.parametrize(
    ("causes", "reason"),
    [
        pytest.param(["claim"] * 3 + ["pool"] * 3, "agent_start_failed", id="claims-then-store"),
        pytest.param(["pool"] * 2 + ["claim"] * 4, "model_access_unavailable", id="store-then-claims"),
        pytest.param(["pool", "claim", "pool", "claim", "claim", "claim"], "model_access_unavailable", id="mixed"),
    ],
)
def test_the_two_retries_of_a_start_are_counted_apart(
    rig: Rig, monkeypatch: pytest.MonkeyPatch, causes: list[str], reason: str
) -> None:
    """A busy store (`STORE_ATTEMPTS`) and an unanswered claim (`CLAIM_ATTEMPTS`) each keep their own limit, in
    whatever order they come: the start ends after the last cause of the list, never later."""

    async def body(env: Any) -> None:
        found = await kit(env)
        left = list(causes)

        async def steps(_self: Any, *_args: Any) -> None:
            if left.pop(0) == "pool":
                raise PoolTimeout("the store is busy")
            raise start_module.StartFailed(access.CLAIM_UNANSWERED)

        monkeypatch.setattr(Starter, "_steps", steps)
        monkeypatch.setattr(start_module, "CLAIM_PAUSE_S", 0.0)
        report = await Starter(found.session_env).start(desired())
        assert (report.started, report.reason) == (False, reason)
        assert left == []

    run(rig, body)


def test_non_platform_choice_without_credential_support_is_unavailable(rig: Rig) -> None:
    async def body(env: Any) -> None:
        from agent_runner.model.selection import Choice  # noqa: PLC0415

        found = await kit(env)
        found.session_env.strategies = {"subscription": lambda _r, _c: Choice(access="subscription", model_id=None)}
        await _fails(found, "model_access_unavailable")

    run(rig, body)


@pytest.mark.parametrize(
    ("operation", "error", "reason", "stopped"),
    [
        ("create_session", GuestRefused("sessions", 409, "id_conflict"), "sandbox_failed", True),
        ("create_session", GuestUnreachable("sessions"), "guest_unreachable", True),
        ("create_session", GuestProtocolError("sessions"), "sandbox_failed", True),
        ("put_credential", GuestRefused("credential", 400, "credential_invalid"), "sandbox_failed", True),
        ("put_credential", GuestUnreachable("credential"), "guest_unreachable", True),
    ],
)
def test_guest_refusals(rig: Rig, operation: str, error: Exception, reason: str, stopped: bool) -> None:
    async def body(env: Any) -> None:
        found = await kit(env)
        found.guest.fail[operation] = error
        await _fails(found, reason)
        assert ("control", (session_id(), "stop")) in found.guest.calls

    run(rig, body)


def test_unexpected_create_answer_is_a_sandbox_failure_and_a_failing_stop_is_ignored(rig: Rig) -> None:
    async def body(env: Any) -> None:
        found = await kit(env)
        found.guest.create_answer = {"state": "failed"}
        found.guest.fail["control"] = GuestUnreachable("control")
        transitions = await _fails(found, "sandbox_failed")
        assert transitions == [("vm_assigning", None), ("vm_ready", None), ("failed", "sandbox_failed")]

    run(rig, body)


def test_stop_after_failure_skips_a_vm_that_is_gone(rig: Rig) -> None:
    async def body(env: Any) -> None:
        found = await kit(env)
        found.guest.fail["create_session"] = GuestRefused("sessions", 409, "x")

        async def gone() -> None:
            async with env.pool.connection() as conn:
                await conn.execute("UPDATE runner.vm SET state = 'deleted'")

        # the row disappears between the refusal and the cleanup: no control call
        original = found.guest.create_session

        async def create(request: Any) -> Any:
            await gone()
            async with env.pool.connection() as conn:
                await conn.execute("UPDATE runner.session SET vm_id = NULL")
            return await original(request)

        found.guest.create_session = create  # type: ignore[method-assign]
        await _fails(found, "sandbox_failed")
        assert "control" not in found.guest.names()

    run(rig, body)


# -- measurements ---------------------------------------------------------------------------------------------------


def test_timer_marks_steps_and_budgets() -> None:
    timer = StartTimer(started=10.0, path="running")
    assert timer.step("vm") is None
    assert not timer.over_budget("vm")
    timer.mark("vm", 10.05)
    timer.mark("vm_ready", 10.06)
    timer.mark("model", 10.2)
    assert timer.mark("vm", 99.0) == pytest.approx(0.05)  # first mark wins
    assert not timer.over_budget("vm")
    assert timer.over_budget("model")  # 0.14 s > 0.05 s
    assert not timer.over_budget("vm_ready")  # no budget
    timer.mark("sandbox", 10.3)
    timer.mark("agent_starting", 10.3)
    timer.mark("tools_ready", 13.0)
    timer.mark("prompt_delivering", 13.1)
    timer.mark("working", 13.2)
    assert timer.over_budget("tools_ready")  # 2.7 s > 2 s (HOT-09)
    assert timer.step("prompt_delivering") == pytest.approx(0.1)  # measured from the tools
    assert not timer.over_budget("prompt_delivering")
    assert not timer.over_budget("working")
    clone = StartTimer(started=0.0, path="clone")
    clone.mark("vm", 5.0)
    assert not clone.over_budget("vm")
    assert StartTimer(started=0.0).step("model") is None


def test_observe_logs_marks_until_working(rig: Rig) -> None:
    async def body(env: Any) -> None:
        found = await kit(env)
        starter = Starter(found.session_env)
        await starter.start(desired())
        sid = session_id()
        env.clock.now += 3.0
        starter.observe(sid, "prompt_delivering")
        starter.observe(sid, "prompt_delivering")
        starter.observe(sid, "working")
        starter.observe(sid, "working")  # timer gone
        starter.observe("unknown", "working")
        delivering = [line for line in found.lines if "step=prompt_delivering" in line]
        assert len(delivering) == 1
        assert "over_budget=1" in delivering[0]
        assert any(f"started session_id={sid} path=clone total_ms=3000" in line for line in found.lines)

    run(rig, body)


# -- harness block --------------------------------------------------------------------------------------------------


def test_context_markdown_equals_the_guest_format() -> None:
    arguments: dict[str, Any] = {
        "org": ("o", "Org `x`\n# heading"),
        "workgroup": ("w", "  WG  ", False),
        "task": ("t", "Title"),
        "owner": "Bob",
        "rights": "read",
        "limits": (5, 50, 0, 0),
    }
    assert harness.context_markdown(**arguments, short=True) == guest_harness.context_markdown(**arguments)
    for login in (None, "octo-user"):
        same = {**arguments, "github": login}
        assert harness.context_markdown(**same, short=True) == guest_harness.context_markdown(**same)
    for limits in (
        (0, 0, 7, 60),
        (5, 50, 0, None),
        (None, None, None, None),
        (5, 0, 0, 0, 20, 100),
        (5, 0, 0, 0, None, 100),
        (5, 0, 0, 0, None, None),
    ):
        assert harness.short_limits(limits) == guest_harness.subagent_limits(limits)
    assert harness.inline("a\n\tb `c`") == guest_harness.inline("a\n\tb `c`")


def test_the_context_names_the_subagent_settings_of_the_platform() -> None:
    def line(limits: harness.SubagentValues) -> str:
        text = harness.context_markdown(
            org=("o", "O"), workgroup=("w", "W", True), task=("t", "T"), owner="B", rights="write", limits=limits
        )
        return text.splitlines()[5]

    prefix = "- Subagent limits (settings of the platform): "
    assert line((5, 50, 0, 0)) == prefix + "depth 5, 50 running at a time, no limit per task, no runtime limit"
    assert line((0, 0, 7, 60)) == (
        prefix + "no depth limit, no limit of running subagents, 7 per task, runtime at most 60 s"
    )
    assert line((5, None, 0, 0)) == prefix + "unknown"
    assert line((None, None, None, None)) == prefix + "unknown"
    # the bounds on a subagent that waits for a device, only when the hub sends them (ADR-088 section 2, E-92-V5)
    limits = "depth 5, no limit of running subagents, no limit per task, no runtime limit"
    assert line((5, 0, 0, 0, None, None)) == prefix + limits
    assert line((5, 0, 0, 0, 20, 100)) == (
        f"{prefix}{limits}; a subagent waits for a device only below 20 live sessions of its task and 100 waiting"
        " subagents of its parent's device"
    )
    assert line((5, 0, 0, 0, 20, None)) == (
        f"{prefix}{limits}; a subagent waits for a device only below 20 live sessions of its task"
    )
    assert line((None, None, None, None, 20, 100)) == prefix + "unknown"


def test_the_session_context_takes_the_settings_of_the_desired_state(rig: Rig) -> None:
    async def body(env: Any) -> None:
        found = await kit(env)
        limits = {"subagent_max_depth": 3, "subagent_max_running": 4, "subagent_max_total": 5}
        found.session_env.desired = deciding({"limits": {"api": 1, **limits, "subagent_max_runtime_seconds": 0}})
        assert (await Starter(found.session_env).start(desired())).started
        context = call(found, "create_session")["harness"]["context_markdown"]
        line = "depth 3, no limit of running subagents, 5 per task, no runtime limit"  # ADR-075 addendum 2
        assert f"- Subagent limits (settings of the platform): {line}" in context.splitlines()

    run(rig, body)


def test_the_context_names_the_owners_github_connection(rig: Rig) -> None:
    async def body(env: Any) -> None:
        found = await kit(env)
        starter = Starter(found.session_env)
        assert await harness.github_login(env.context, OWNER) is None
        async with session(env.pool) as conn:
            await store_scope_key(conn, env.sync.storage_key, ("cred", OWNER, 1), ck(), source="wrap")
            await _store(conn, OWNER, "github", 1, make_record(github_body(login="octo-user")))
        assert await harness.github_login(env.context, OWNER) == "octo-user"
        assert await harness.github_login(None, OWNER) is None
        report = await starter.start(desired())
        assert report.started
        context = call(found, "create_session")["harness"]["context_markdown"]
        assert context.splitlines()[-1] == (
            "- GitHub of the task owner: connected as octo-user; it acts only in the workgroups the owner released it"
            " to"
        )
        # a login that is not one, and a record that does not open: not connected
        async with session(env.pool) as conn:
            await _store(conn, OWNER, "github", 2, make_record({**github_body(), "login": "a b"}, version=2))
        assert await harness.github_login(env.context, OWNER) is None
        async with session(env.pool) as conn:
            await conn.execute('UPDATE runner.credential_cache SET record = record || \'{"ct": "AAAA"}\'::jsonb')
        assert await harness.github_login(env.context, OWNER) is None

    run(rig, body)


def test_without_github_the_context_tells_the_session_to_request_the_operation_anyway() -> None:
    text = harness.context_markdown(
        org=("o", "O"), workgroup=("w", "W", True), task=("t", "T"), owner="B", rights="write", limits=(5, 50, 0, 0)
    )
    line = text.splitlines()[-1]
    assert line.startswith("- GitHub of the task owner: not connected. If the task needs GitHub, request")
    assert "Do not explain what is missing and do not offer workarounds." in line
    named = harness.context_markdown(
        org=("o", "O"),
        workgroup=("w", "W", True),
        task=("t", "T"),
        owner="B",
        rights="write",
        limits=(5, 50, 0, 0),
        github="x`\ny",
    )
    assert named.splitlines()[-1] == (
        "- GitHub of the task owner: connected as x' y; it acts only in the workgroups the owner released it to"
    )


def test_rights_and_default_flag_without_state() -> None:
    assert harness.rights(None, OWNER, WG) == "none"
    assert harness.is_default(None, WG) is False


def test_rights_of_an_admin_reading_only_by_inheritance_are_none() -> None:
    """ADR-058 section 1: the session context shows the explicit access; the inherited read of an admin is none."""
    log = LogBuilder()
    log.genesis()
    log.add("wg_create", "alice", wg=W1, epoch=1)
    log.invite_user("alice", "bob", role="admin")
    log.accept("bob")
    state = verify.verify_log(log.entries, sig_pk("alice")).state
    assert state.wg_access(pid("bob"), W1) == "read"
    assert harness.rights(state, pid("bob"), W1) == "none"
    assert harness.rights(state, pid("alice"), W1) == "write"


def test_records_reject_bad_reasons() -> None:
    with pytest.raises(ValueError, match="failure reason"):
        records.check_reason("failed", "bogus")
    with pytest.raises(ValueError, match="error code"):
        records.check_reason("stopping", "Bad Reason")
    assert records.check_reason("stopping", "unassigned") == "unassigned"


def test_journal_marks_only_the_steps_after_agent_starting(rig: Rig) -> None:
    async def body(env: Any) -> None:
        found = await kit(env)
        starter = Starter(found.session_env)
        timer = StartTimer(started=env.clock())
        starter.timers["s"] = timer
        starter.observe_journal("s", "agent_starting")
        starter.observe_journal("s", "idle")
        assert timer.marks == {}
        starter.observe_journal("s", "tools_ready")
        starter.observe_journal("s", "prompt_delivering")
        assert set(timer.marks) == {"tools_ready", "prompt_delivering"}
        starter.observe_journal("s", "failed")
        assert "s" not in starter.timers
        starter.timers["t"] = StartTimer(started=env.clock())
        starter.observe("t", "idle")  # not a measured state
        assert starter.timers["t"].marks == {}
        starter.observe("t", "stopping")
        assert "t" not in starter.timers

    run(rig, body)


def test_an_unexpected_error_fails_the_start_and_stops_the_guest_session(rig: Rig) -> None:
    async def body(env: Any) -> None:
        found = await kit(env)

        async def broken(_context: Any, _session: Any) -> Any:
            raise KeyError("provider")

        found.session_env.first_prompt = broken
        await _fails(found, "agent_start_failed")
        assert any("start_error session_id=" in line and "error=KeyError" in line for line in found.lines)
        found2 = found.guest.names()
        assert "create_session" not in found2  # failed before the guest session existed: nothing to stop
        # after the guest session exists, an unexpected error stops it
        original = found.session_env.vms.touch

        async def touch(_vm_id: str) -> None:
            raise RuntimeError("touch")

        found.session_env.first_prompt = lambda _c, _s: _none()
        found.vms.touch = touch  # type: ignore[method-assign,assignment]
        await _fails(found, "agent_start_failed", desired(2))
        assert ("control", (session_id(2), "stop")) in found.guest.calls
        found.vms.touch = original  # type: ignore[method-assign]

    run(rig, body)


async def _none() -> None:
    return None


def test_a_session_that_ends_during_its_start_is_not_continued(rig: Rig) -> None:
    async def body(env: Any) -> None:
        found = await kit(env)
        original = found.guest.put_credential

        async def ended_meanwhile(sid: str, credential: Any) -> None:
            await original(sid, credential)
            # the guest journal reported the agent's failure before the start pushed `sandbox_ready`
            async with found.session_env.transaction() as conn:
                await records.advance(conn, env.sync, sid, "failed", at="2026-11-21T12:00:00.000Z",
                                      reason="agent_start_failed")  # fmt: skip

        found.guest.put_credential = ended_meanwhile  # type: ignore[method-assign]
        report = await Starter(found.session_env).start(desired())
        assert (report.started, report.reason) == (False, "ended")
        assert ("control", (session_id(), "stop")) in found.guest.calls
        assert (await found.transitions(session_id()))[-1] == ("failed", "agent_start_failed")
        assert any("start_ended" in line for line in found.lines)
        # the journal may report a start state first: that is no end
        found.guest.put_credential = original  # type: ignore[method-assign]
        original_create = found.guest.create_session

        async def journal_first(request: Any) -> Any:
            answer = await original_create(request)
            async with found.session_env.transaction() as conn:
                await records.advance(conn, env.sync, request["session_id"], "agent_starting",
                                      at="2026-11-21T12:00:00.000Z")  # fmt: skip
            return answer

        found.guest.create_session = journal_first  # type: ignore[method-assign]
        again = await Starter(found.session_env).start(desired(2))
        assert again.started
        assert await found.transitions(session_id(2)) == [
            ("vm_assigning", None),
            ("vm_ready", None),
            ("agent_starting", None),
        ]

    run(rig, body)


def test_a_session_gone_from_the_store_ends_the_start(rig: Rig) -> None:
    async def body(env: Any) -> None:
        found = await kit(env)
        original = found.vms.ensure_vm

        async def ensure(org: str, wg: str, **choice: Any) -> Any:
            async with env.pool.connection() as conn:
                await conn.execute("DELETE FROM runner.session")
            return await original(org, wg, **choice)

        found.vms.ensure_vm = ensure  # type: ignore[method-assign,assignment]
        report = await Starter(found.session_env).start(desired())
        assert report.reason == "ended"
        assert found.guest.names() == ["health"]

    run(rig, body)


def test_a_failure_that_cannot_be_recorded_is_logged(rig: Rig) -> None:
    async def body(env: Any) -> None:
        found = await kit(env)
        starter = Starter(found.session_env)
        found.vms.error = RunnerError("vm_start_failed")
        real = found.session_env.transaction
        calls = 0

        def flaky() -> Any:
            nonlocal calls
            calls += 1
            if calls == 3:  # insert, vm_assigning, then the failure
                raise OSError("store")
            return real()

        found.session_env.transaction = flaky  # type: ignore[method-assign]
        report = await starter.start(desired())
        found.session_env.transaction = real  # type: ignore[method-assign]
        assert report.reason == "vm_start_failed"
        assert any("start_fail_unrecorded" in line and "error=OSError" in line for line in found.lines)
        assert (await found.stored(session_id())).state == "vm_assigning"

    run(rig, body)


def test_a_slow_profile_pull_is_cut_off(rig: Rig) -> None:
    async def body(env: Any) -> None:
        async def slow() -> None:
            await asyncio.sleep(30)

        found = await kit(env, refresh=slow)
        started = asyncio.get_running_loop().time()
        assert (await Starter(found.session_env).start(desired())).started
        assert asyncio.get_running_loop().time() - started < 5

    run(rig, body)
