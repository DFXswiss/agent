"""U-RUN-queries across workgroups (ADR-089 as amended by ADR-636, KONZEPT E-71 point 2C; 03-api.md section 8.1 "Read
scope").

A session reads only its own workgroup and the organization level, whoever instructs it - a process analysis too.
The person of the turn is captured when the read arrives, for the audit.

- `rights.decide` is a pure function: its table of cases (own workgroup, another one, admin inheritance, a device not
  assigned, an archived or unknown workgroup) runs without a store;
- the rig suites read through the real path (journal record -> handler -> tool -> audit) in the fixture org: the
  runner device serves the default workgroup and workgroup one, not workgroup two (`kit.py`).
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from agent_runner.crypto.ids import uuid7
from agent_runner.crypto.log.state import ADMIN, DEVICE, MEMBER, USER, OrgState, Principal, Workgroup
from agent_runner.queries.rights import (
    NO_ACCESS,
    OWN_ONLY,
    SUPPORT_RELEASED,
    ReadRefused,
    decide,
)
from agent_runner.subagents import instructions
from agent_runner.subagents.extensions import QueryCall, QueryOutcome

from ..reconcile.rig import Rig, pid
from .kit import ALICE, BOB, CAROL, ORG, TASK, TASK_ONE, TASK_TWO, WG, WG_ONE, WG_TWO, RKit, run, task_row

# -- the decision table ----------------------------------------------------------------------------------------------

OWNER, HUMAN, ADMIN_USER, OUTSIDER, GONE = (pid(f"decide/{n}") for n in ("owner", "human", "admin", "out", "gone"))
DEV = pid("decide/device")
OWN, OTHER, UNSERVED, ARCHIVED, DEFAULT = (pid(f"decide/wg/{n}") for n in ("own", "w", "unserved", "arch", "def"))
NOWHERE = pid("decide/wg/none")


def _principal(principal: str, kind: str, role: str, *, removed: int | None = None) -> Principal:
    return Principal(id=principal, kind=kind, role=role, kem="k", sig="s", joined_seq=0, removed_seq=removed)


def decision_state() -> OrgState:
    """The org of the table: the owner reads every workgroup but the archived one explicitly, the human two of them;
    the admin has no explicit access beyond its own workgroup; the device serves all but `UNSERVED`."""
    principals = {
        OWNER: _principal(OWNER, USER, MEMBER),
        HUMAN: _principal(HUMAN, USER, MEMBER),
        ADMIN_USER: _principal(ADMIN_USER, USER, ADMIN),
        OUTSIDER: _principal(OUTSIDER, USER, MEMBER),
        GONE: _principal(GONE, USER, MEMBER, removed=9),
        DEV: _principal(DEV, DEVICE, DEVICE),
    }
    workgroups = {
        wg: Workgroup(id=wg, default=wg == DEFAULT, created_seq=1, archived_seq=5 if wg == ARCHIVED else None)
        for wg in (OWN, OTHER, UNSERVED, ARCHIVED, DEFAULT)
    }
    access = {
        (OWNER, OWN): "write",
        (OWNER, OTHER): "read",
        (OWNER, UNSERVED): "read",
        (OWNER, ARCHIVED): "read",
        (HUMAN, OWN): "write",
        (HUMAN, OTHER): "write",
        (HUMAN, UNSERVED): "read",
        (HUMAN, ARCHIVED): "read",
        (OUTSIDER, OWN): "write",
        (ADMIN_USER, OWN): "write",
        (GONE, OTHER): "write",
    }
    assignments = {(DEV, wg): 1 for wg in (OWN, OTHER, ARCHIVED, DEFAULT)}
    return OrgState(
        org=pid("decide/org"),
        founder="f",
        default_wg=DEFAULT,
        private=True,
        seq=10,
        head="h",
        principals=principals,
        invites={},
        workgroups=workgroups,
        access=access,
        assignments=assignments,
        epochs={},
        epoch_authors={},
    )


# (case, owner, workgroup, own workgroup, expected access or refusal)
DECISIONS: tuple[tuple[str, str, str, str, str | ReadRefused], ...] = (
    ("own workgroup: the owner's explicit access", OWNER, OWN, OWN, "write"),
    ("own workgroup read by an admin by inheritance only", ADMIN_USER, OTHER, OTHER, NO_ACCESS),
    ("another workgroup the owner reads: never (E-71 2C)", OWNER, OTHER, OWN, OWN_ONLY),
    ("the default workgroup: never either", OWNER, DEFAULT, OWN, OWN_ONLY),
    ("an admin owner's inherited read: never either", ADMIN_USER, OTHER, OWN, OWN_ONLY),
    ("an archived workgroup: the same answer", OWNER, ARCHIVED, OWN, OWN_ONLY),
    ("no such workgroup: the same answer", OWNER, NOWHERE, OWN, OWN_ONLY),
    ("not served: the same answer", OWNER, UNSERVED, OWN, OWN_ONLY),
)


@pytest.mark.parametrize(
    ("owner", "wg", "own", "expected"),
    [case[1:] for case in DECISIONS],
    ids=[case[0] for case in DECISIONS],
)
def test_the_decision_table(owner: str, wg: str, own: str, expected: str | ReadRefused) -> None:
    state = decision_state()
    if isinstance(expected, str):
        assert decide(state, own_wg=own, owner_id=owner, wg_id=wg) == expected
        return
    with pytest.raises(ReadRefused) as caught:
        decide(state, own_wg=own, owner_id=owner, wg_id=wg)
    refused = caught.value
    assert (refused.error, refused.message, refused.wg_id) == (expected.error, expected.message, wg)


# -- reads through the session ---------------------------------------------------------------------------------------

E1, E2 = "01930006-0000-7000-8000-000000000101", "01930006-0000-7000-8000-000000000102"
OWN_ONLY_ERROR = {"error": "forbidden", "message": OWN_ONLY.message}
NO_TASK = {"error": "not_found", "message": "There is no such task you can read."}


def research(k: RKit) -> None:
    """Content of workgroup one (title, chat, whiteboards) and of the default workgroup."""
    k.events.title(TASK_ONE, "Read the paper", wg=WG_ONE, author="carol")
    k.events.prompt(TASK_ONE, "Summarise the paper.", wg=WG_ONE, author="carol")
    k.events.board("whiteboard.entry", E1, {"level": "workgroup", "text": "Lab notes"}, level="workgroup", wg=WG_ONE)
    k.events.board(
        "whiteboard.entry", E2, {"level": "task", "text": "Paper notes"}, level="task", wg=WG_ONE, task=TASK_ONE
    )
    k.events.prompt(TASK, "Fix the login.")
    k.hub.tasks = [task_row(TASK_ONE, WG_ONE, owner=CAROL, n=2), task_row(TASK, n=1)]


async def audit_of(k: RKit, index: int = -1) -> tuple[str, Mapping[str, Any]]:
    audit = (await k.read_audits())[index]
    return audit["result"], audit["detail"]


def names_in_context(found: Mapping[str, Any]) -> tuple[str, str, str]:
    """The organization, workgroup and task owner names of a `get_context` answer."""
    return found["org"]["name"], found["workgroup"]["name"], found["task"]["owner"]["display_name"]


async def only_own(k: RKit, sid: str, person: str | None) -> None:
    """Every read of workgroup one or of its task is refused, whoever instructs; the own workgroup and the
    organization level are read; the audit names the person of the turn."""
    for tool, arguments in (
        ("list_tasks", {"workgroup_id": WG_ONE}),
        ("list_members", {"scope": "workgroup", "workgroup_id": WG_ONE}),
        ("get_whiteboard", {"level": "workgroup", "workgroup_id": WG_ONE}),
    ):
        answer = await k.read(sid, tool, arguments)
        assert answer["error"] == OWN_ONLY_ERROR, tool
        assert await audit_of(k) == ("denied", {"result_count": 0, "read_wg_id": WG_ONE, "triggered_by": person})
    for tool, arguments in (
        ("get_task", {"task_id": TASK_ONE}),
        ("get_task_messages", {"task_id": TASK_ONE}),
        ("get_whiteboard", {"level": "task", "task_id": TASK_ONE}),
    ):
        answer = await k.read(sid, tool, arguments)
        assert answer["error"] == NO_TASK, tool
        assert await audit_of(k) == ("denied", {"result_count": 0, "read_wg_id": WG_ONE, "triggered_by": person})
    assert (await k.ok(sid, "list_tasks", {"workgroup_id": WG}))["tasks"][0]["id"] == TASK
    assert await audit_of(k) == ("ok", {"result_count": 1, "read_wg_id": WG, "triggered_by": person})
    assert (await k.ok(sid, "list_tasks"))["tasks"][0]["id"] == TASK
    assert await k.ok(sid, "get_whiteboard", {"level": "workgroup"}) == {"entries": []}
    org = await k.ok(sid, "list_members", {"scope": "org"})
    assert await audit_of(k) == (
        "ok",
        {"result_count": len(org["members"]), "read_wg_id": None, "triggered_by": person},
    )
    listed = (await k.ok(sid, "list_workgroups"))["workgroups"]
    assert {w["id"]: w["my_access"] for w in listed} == {WG: "write", WG_ONE: None, WG_TWO: None}


def test_a_session_reads_only_its_own_workgroup_whoever_instructs_it(rig: Rig) -> None:
    """KONZEPT E-71 point 2C: the owner alice and bob both read workgroup one, carol owns its task; a session of
    alice's task reads none of it - instructed by alice, by bob or by nobody known (a typed turn without one writer)."""

    async def body(k: RKit) -> None:
        research(k)
        await k.pull()
        sid = await k.session(1)
        for person in (ALICE, BOB, None):
            await k.instruct(sid, person)
            await only_own(k, sid, person)

    run(rig, body)


def test_a_workgroup_this_device_does_not_serve_is_refused_like_any_other(rig: Rig) -> None:
    async def body(k: RKit) -> None:
        await k.pull()
        sid = await k.session(1)
        await k.instruct(sid, ALICE)
        answer = await k.read(sid, "list_tasks", {"workgroup_id": WG_TWO})
        assert answer["error"] == OWN_ONLY_ERROR
        assert await audit_of(k) == ("denied", {"result_count": 0, "read_wg_id": WG_TWO, "triggered_by": ALICE})
        # a task the hub names in that workgroup is no task the session can read
        k.hub.raw[f"/v1/device/tasks/{TASK_TWO}"] = (
            200,
            {"task": task_row(TASK_TWO, WG_TWO), "sessions": [], "operations": []},
        )
        assert await k.error(sid, "get_task", {"task_id": TASK_TWO}) == "not_found"
        assert await audit_of(k) == ("denied", {"result_count": 0, "read_wg_id": WG_TWO, "triggered_by": ALICE})

    run(rig, body, profiles=True)


def test_a_person_who_left_does_not_take_the_reads_of_the_task_away(rig: Rig) -> None:
    """The person of the turn decides nothing: bob instructed and was removed from the organization since; the
    session of alice's task keeps reading its own workgroup and the organization level (the audit names nobody's
    rights, only bob as the person of the turn)."""

    async def body(k: RKit) -> None:
        await k.pull()
        sid = await k.session(1)
        await k.instruct(sid, BOB)
        await k.extend(lambda log: log.add("remove", "alice", subject=BOB))
        for tool, arguments in (("list_workgroups", {}), ("list_tasks", {}), ("get_whiteboard", {"level": "org"})):
            assert (await k.read(sid, tool, arguments))["status"] == "ok", tool
            assert (await audit_of(k))[1]["triggered_by"] == BOB

    run(rig, body)


def test_a_task_owner_who_lost_the_workgroup_reads_it_no_more(rig: Rig) -> None:
    async def body(k: RKit) -> None:
        research(k)
        await k.pull()
        sid = await k.session(1, wg=WG_ONE, owner=CAROL, task=TASK_ONE)
        await k.instruct(sid, BOB)
        assert (await k.ok(sid, "list_tasks"))["tasks"][0]["id"] == TASK_ONE
        await k.extend(lambda log: log.add("ungrant", "alice", subject=CAROL, wg=WG_ONE))
        answer = await k.read(sid, "list_tasks", {})
        assert answer["error"] == {"error": "forbidden", "message": NO_ACCESS.message}

    run(rig, body)


def test_a_hub_naming_a_wrong_workgroup_yields_no_content_of_another(rig: Rig) -> None:
    async def body(k: RKit) -> None:
        research(k)
        await k.pull()
        sid = await k.session(1, wg=WG_ONE, owner=CAROL, task=TASK_ONE)
        await k.instruct(sid, CAROL)
        # the hub presents the default workgroup's task as one of workgroup one: its chat is sealed in the default
        # workgroup's scope, so nothing of it is read under workgroup one
        k.hub.raw[f"/v1/device/tasks/{TASK}"] = (
            200,
            {"task": task_row(TASK, WG_ONE), "sessions": [], "operations": []},
        )
        assert await k.ok(sid, "get_task_messages", {"task_id": TASK}) == {"messages": [], "next_after": None}
        assert await k.ok(sid, "get_whiteboard", {"level": "task", "task_id": TASK}) == {"entries": []}
        # a workgroup the log does not know, and a row without a workgroup
        stranger = "01930006-0000-7000-8000-0000000000fe"
        k.hub.raw[f"/v1/device/tasks/{TASK}"] = (
            200,
            {"task": task_row(TASK, stranger), "sessions": [], "operations": []},
        )
        assert await k.error(sid, "get_task", {"task_id": TASK}) == "not_found"
        assert await audit_of(k) == ("denied", {"result_count": 0, "read_wg_id": None, "triggered_by": CAROL})
        k.hub.raw[f"/v1/device/tasks/{TASK}"] = (200, {"task": {**task_row(TASK), "wg_id": 7}, "sessions": []})
        assert await k.error(sid, "get_task", {"task_id": TASK}) == "unavailable"

    run(rig, body)


def test_workgroup_arguments_are_checked(rig: Rig) -> None:
    async def body(k: RKit) -> None:
        sid = await k.session(1)
        await k.instruct(sid, ALICE)
        for tool, arguments in (
            ("list_tasks", {"workgroup_id": "x"}),
            ("list_tasks", {"workgroup_id": 1}),
            ("list_members", {"scope": "org", "workgroup_id": WG_ONE}),
            ("get_whiteboard", {"level": "org", "workgroup_id": WG_ONE}),
            ("get_whiteboard", {"level": "task", "task_id": TASK_ONE, "workgroup_id": WG_ONE}),
            ("list_operations", {"task_id": TASK_ONE}),
        ):
            assert await k.error(sid, tool, arguments) == "params_invalid", (tool, arguments)
            assert await audit_of(k) == ("failed", {"result_count": 0, "read_wg_id": None, "triggered_by": ALICE})

    run(rig, body)


def test_the_person_captured_when_the_read_arrived_is_named_in_the_audit(rig: Rig) -> None:
    """ADR-089 section 1 with ADR-636: the person of the turn is captured when the read arrives and named in its
    audit; a prompt of another person accepted meanwhile changes neither the answer nor the person named."""

    async def body(k: RKit) -> None:
        research(k)
        await k.pull()
        sid = await k.session(1)
        controller = k.skit.controller
        real = controller.tools["list_tasks"]
        gate = asyncio.Event()
        seen: list[str | None] = []

        async def gated(call: QueryCall) -> QueryOutcome:
            await gate.wait()
            seen.append(call.actor_id)
            return await real(call)

        controller.tools["list_tasks"] = gated
        await k.instruct(sid, BOB)
        pending = await k.journal_read(sid, "list_tasks", {})
        await k.instruct(sid, None)
        gate.set()
        await k.skit.settle_queries()
        assert k.answer(pending, "list_tasks")["status"] == "ok"
        assert await audit_of(k) == ("ok", {"result_count": 1, "read_wg_id": WG, "triggered_by": BOB})
        gate.clear()
        pending = await k.journal_read(sid, "list_tasks", {})
        await k.instruct(sid, BOB)
        gate.set()
        await k.skit.settle_queries()
        assert k.answer(pending, "list_tasks")["status"] == "ok"
        assert await audit_of(k) == ("ok", {"result_count": 1, "read_wg_id": WG, "triggered_by": None})
        assert seen == [BOB, None]

    run(rig, body)


def test_reads_keep_the_org_of_the_session(rig: Rig) -> None:
    async def body(k: RKit) -> None:
        research(k)
        await k.pull()
        sid = await k.session(1, wg=WG_ONE, owner=CAROL, task=TASK_ONE)
        await k.instruct(sid, BOB)
        path = f"/v1/device/workgroups/{WG_ONE}/tasks"
        k.hub.raw[path] = (200, {"tasks": [{**task_row(TASK_ONE, WG_ONE), "org_id": WG}, task_row(TASK, WG)]})
        assert await k.ok(sid, "list_tasks", {}) == {"tasks": [], "next_before": None}

    run(rig, body)


def test_a_child_reads_like_its_task_and_names_the_person_of_its_instruction(rig: Rig) -> None:
    """ADR-088 section 1 with ADR-636: a child session reads its task's own workgroup whichever instruction it works
    on; the audit names the person of that instruction."""

    async def body(k: RKit) -> None:
        research(k)
        await k.pull()
        parent = await k.session(1)
        child = await k.session(2, depth=1, parent=parent)
        start = datetime(2026, 11, 21, 12, 0, tzinfo=UTC)
        ids = {actor: uuid7() for actor in (ALICE, BOB)}
        async with k.env.pool.connection() as conn:
            for n, actor in enumerate((ALICE, BOB)):
                at = start + timedelta(seconds=n)
                await instructions.add(
                    conn,
                    operation_id=ids[actor],
                    child_id=child,
                    parent_id=parent,
                    actor_id=actor,
                    created_at=at,
                    delivered_at=at,
                )
        await k.skit.state(child, "prompt_accepted", prompt_id=ids[ALICE])
        assert (await k.ok(child, "list_tasks"))["tasks"][0]["id"] == TASK
        assert await audit_of(k) == ("ok", {"result_count": 1, "read_wg_id": WG, "triggered_by": ALICE})
        assert (await k.read(child, "list_tasks", {"workgroup_id": WG_ONE}))["error"] == OWN_ONLY_ERROR
        await k.skit.state(child, "idle")
        await k.skit.state(child, "prompt_accepted", prompt_id=ids[BOB])
        assert (await k.ok(child, "list_tasks"))["tasks"][0]["id"] == TASK
        assert await audit_of(k) == ("ok", {"result_count": 1, "read_wg_id": WG, "triggered_by": BOB})

    run(rig, body)


def test_a_support_person_instructing_changes_nothing_of_the_reads(rig: Rig) -> None:
    """ADR-096 with ADR-636: a support person of the verified platform log instructs a session; it reads its own
    workgroup with or without a release to support, and never another one. While the workgroup is released to support,
    no turn reads what is sealed under the organization key (org whiteboard, `list_members` of either scope,
    `list_workgroups`), whoever started it: support persons write in its tasks (#566 in terms of E-71). `get_context`
    then shows the organization, workgroup and owner by their IDs."""
    from agent_runner.crypto.log import vectors as v  # noqa: PLC0415 - only this test needs the vector identities

    sam = pid("sam")
    org_reads: tuple[tuple[str, dict[str, Any]], ...] = (
        ("get_whiteboard", {"level": "org"}),
        ("list_members", {"scope": "org"}),
        ("list_members", {"scope": "workgroup"}),
        ("list_workgroups", {}),
    )

    async def body(k: RKit) -> None:
        k.events.board("whiteboard.entry", pid("entry/org-only"), {"level": "org", "text": "org only"}, level="org")
        await k.pull()
        k.env.world.platform.add("user_certify", user=sam, pub=v.pub("sam"))
        k.env.world.platform.add("role_grant", subject=sam, role="support")
        await k.extend()
        sid = await k.session(1)
        k.hub.tasks = [task_row(TASK)]
        # no release yet: a turn with an unknown instructing human reads the organization level (ADR-089)
        for tool, arguments in org_reads:
            assert (await k.read(sid, tool, arguments))["status"] == "ok", tool
        await k.instruct(sid, sam)
        assert (await k.read(sid, "list_tasks", {}))["status"] == "ok"
        await k.extend(lambda log: log.add("support_grant", "alice", wg=WG, access="write"))
        assert (await k.read(sid, "list_tasks", {}))["status"] == "ok"
        assert (await k.read(sid, "list_tasks", {"workgroup_id": WG_ONE}))["error"] == OWN_ONLY_ERROR
        # while the workgroup is released to support, no turn reads the organization level, whoever started it
        # (support persons write in its tasks): the support person, nobody known, and the member bob alike
        refused = {"error": "forbidden", "message": SUPPORT_RELEASED.message}
        for actor in (sam, None, BOB):
            await k.instruct(sid, actor)
            for tool, arguments in org_reads:
                assert (await k.read(sid, tool, arguments))["error"] == refused, (actor, tool)
                assert await audit_of(k) == ("denied", {"result_count": 0, "read_wg_id": None, "triggered_by": actor})
            # `get_context` answers, with the IDs instead of the names sealed under the organization key
            assert names_in_context(await k.ok(sid, "get_context")) == (ORG, WG, ALICE), actor
            assert (await k.read(sid, "list_tasks", {}))["status"] == "ok", actor

    run(rig, body)
