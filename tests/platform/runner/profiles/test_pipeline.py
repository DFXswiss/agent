"""U-RUN-profiles (KOR-51, ADR-094 section 3): the pipeline checks every operation against the session's effective
profile before anything else (a refusal is registered `rejected` with `rights_denied` and a sentence), checks the
profile a `subagent.request` names and registers it as `child_profile`, and keeps the child's profile the hub answers.
Without a profile nothing changes (A1, E-11)."""

from __future__ import annotations

from typing import Any

import pytest
from psycopg.types.json import Jsonb

from agent_runner.operations import register
from agent_runner.profiles import model, state

from ..operations.kit import ok, run, setup
from ..reconcile.rig import Env, Rig
from ..sessions.kit import WG, session_id
from .test_state import NARROW, READ_ONLY

SUBAGENT = {"purpose": "Review", "prompt": "Review PR 7."}
TITLE = {"title": "Fix"}
CHILD = session_id(42)
REJECTED = {"state": "rejected", "error_code": "rights_denied"}
CHILD_PROFILE = {"name": "narrow", "operations": ["github.get_issue"], "reads": "task"}


async def _section(env: Env, sessions: dict[str, Any], names: dict[str, Any] | None = None) -> None:
    async with env.pool.connection() as conn:
        await conn.execute(
            "INSERT INTO runner.profile_state (id, section, received_at) VALUES (1, %s, now())"
            " ON CONFLICT (id) DO UPDATE SET section = EXCLUDED.section",
            (Jsonb({"api": 1, "sessions": sessions, "workgroups": {WG: names or {}}}),),
        )


def test_without_a_profile_nothing_changes(rig: Rig) -> None:
    async def body(env: Env) -> None:
        kit_ = await setup(env, executors={"task.set_title": ok, "subagent.request": ok})
        sid = await kit_.session()
        assert (await kit_.run(sid, "task.set_title", TITLE)).state == "succeeded"
        await _section(env, {sid: None})
        assert (await kit_.run(sid, "task.set_title", TITLE)).state == "succeeded"
        kit_.hub.decisions.append({"state": "accepted", "child_session_id": CHILD})
        await kit_.run(sid, "subagent.request", SUBAGENT)
        assert "child_profile" not in kit_.hub.requests[-1]

    run(rig, body)


MAIN_NEXT = (
    "A person can change the task's profile. Do the work that needs none of it first, then record an open"
    " step for the person with person.request and the reason missing_access."
)
SUBAGENT_NEXT = (
    "which does not allow task.set_title. Do the work that needs none of it, then report this refusal and the work you"
    " completed to the session that started you; never ask a person."
)


@pytest.mark.parametrize(("depth", "who"), [(0, MAIN_NEXT), (1, SUBAGENT_NEXT)])
def test_a_type_outside_the_profile_is_rejected_locally(rig: Rig, depth: int, who: str) -> None:
    """ADR-2911, #2310: the refusal tells a main session to do its independent work and then record an open step with
    the reason `missing_access`, and a subagent to report the refusal and its completed work to its main agent, never
    to ask a person."""

    async def body(env: Env) -> None:
        kit_ = await setup(env, executors={"task.set_title": ok})
        sid = await kit_.session(depth=depth)
        await _section(env, {sid: READ_ONLY})
        kit_.hub.decisions.append(REJECTED)
        op = await kit_.run(sid, "task.set_title", TITLE)
        assert op.state == "rejected"
        sent = kit_.hub.requests[-1]
        assert (sent["local_check"], sent["error_code"]) == ("rejected", "rights_denied")
        [answer] = kit_.answers()
        assert answer["error"]["code"] == "rights_denied"
        assert "profile read_only, which does not allow task.set_title" in answer["error"]["message"]
        assert who in answer["error"]["message"]
        assert ("ask a person" in answer["error"]["message"]) is (depth > 0)  # only as "never ask a person"

    run(rig, body)


def test_the_child_profile_is_checked_registered_and_kept(rig: Rig) -> None:
    async def body(env: Env) -> None:
        kit_ = await setup(env, executors={"subagent.request": ok})
        sid = await kit_.session()
        await _section(
            env,
            {sid: READ_ONLY},
            {
                "narrow": NARROW,
                "read_only": READ_ONLY,
                "wide": {**NARROW, "name": "wide", "operations": ["github.push"]},
            },
        )
        kit_.hub.decisions.append({"state": "accepted", "child_session_id": CHILD, "child_profile": CHILD_PROFILE})
        op = await kit_.run(sid, "subagent.request", {**SUBAGENT, "profile": "narrow"})
        assert op.state == "succeeded", op.answer
        assert kit_.hub.requests[-1]["child_profile"] == "narrow"
        async with env.pool.connection() as conn:
            assert await state.effective(conn, CHILD, sid) == model.parse(CHILD_PROFILE)
        for name in ("wide", "unknown"):
            kit_.hub.decisions.append(REJECTED)
            refused = await kit_.run(sid, "subagent.request", {**SUBAGENT, "prompt": name, "profile": name})
            assert refused.state == "rejected"
            assert kit_.hub.requests[-1]["error_code"] == "rights_denied"
        kit_.hub.decisions.append({"state": "rejected", "error_code": "params_invalid"})
        invalid = await kit_.run(sid, "subagent.request", {**SUBAGENT, "prompt": "x", "profile": "Bad Name"})
        assert kit_.hub.requests[-1]["error_code"] == "params_invalid"
        assert invalid.state == "rejected"

    run(rig, body)


def test_a_child_accepted_without_a_named_profile_keeps_nothing(rig: Rig) -> None:
    async def body(env: Env) -> None:
        kit_ = await setup(env, executors={"subagent.request": ok})
        sid = await kit_.session()
        await _section(env, {sid: READ_ONLY})
        kit_.hub.decisions.append({"state": "accepted", "child_session_id": CHILD})
        assert (await kit_.run(sid, "subagent.request", SUBAGENT)).state == "succeeded"
        async with env.pool.connection() as conn:
            cursor = await conn.execute("SELECT count(*) FROM runner.session_profile")
            assert await cursor.fetchone() == (0,)
            assert await state.effective(conn, CHILD, sid) == model.parse(READ_ONLY)

    run(rig, body)


ORCHESTRATING = ["github.get_issue", "review.verdict", "subagent.request"]
TASK_ORCHESTRATOR: dict[str, Any] = {
    "name": "task_orchestrator",
    "operations": ORCHESTRATING,
    "reads": "all",
    "withheld_tools": ["Edit", "NotebookEdit", "Write"],
    "brief": "orchestrator_session",
    "children_at_hub": True,
}
"""A part of the built-in snapshot of ADR-1012 section 2 as the hub sends it to a runner with `profile.tools`
(`agent_hub.profiles.device_state.device_json`): it may start subagents but writes no code, and its children are checked
by the hub (rule E-76)."""
NAMED_ONLY = {key: value for key, value in TASK_ORCHESTRATOR.items() if key in ("name", "operations", "reads")}
"""The same profile without what the hub decided beyond the types (an older hub's form)."""
DEVELOPMENT = {"name": "development", "operations": ["github.commit", "github.push", "workvm.request"], "reads": "all"}


def test_the_task_orchestrator_leaves_the_child_profile_to_the_hub(rig: Rig) -> None:
    """ADR-1012 section 2: a child profile that allows more than the orchestrator session is not refused locally (the
    hub checks it against the task's ceiling without the computed profile); it is registered as `child_profile`, and
    the child keeps the profile the hub answers, never its parent's. An unknown name is still refused, and every profile
    the hub did not mark `children_at_hub` keeps the `within` check - also one named `task_orchestrator` (rule E-76)."""

    async def body(env: Env) -> None:
        kit_ = await setup(env, executors={"subagent.request": ok, "task.set_title": ok})
        sid = await kit_.session()
        other = await kit_.session(2)
        names = {"development": DEVELOPMENT, "task_orchestrator": TASK_ORCHESTRATOR}
        await _section(env, {sid: TASK_ORCHESTRATOR, other: NAMED_ONLY}, names)
        kit_.hub.decisions.append({"state": "accepted", "child_session_id": CHILD, "child_profile": DEVELOPMENT})
        op = await kit_.run(sid, "subagent.request", {**SUBAGENT, "profile": "development"})
        assert op.state == "succeeded", op.answer
        assert kit_.hub.requests[-1]["child_profile"] == "development"
        assert kit_.hub.requests[-1]["local_check"] == "passed"
        async with env.pool.connection() as conn:
            assert await state.effective(conn, CHILD, sid) == model.parse(DEVELOPMENT)
        # an unknown name stays refused locally
        kit_.hub.decisions.append(REJECTED)
        unknown = await kit_.run(sid, "subagent.request", {**SUBAGENT, "prompt": "u", "profile": "unknown"})
        assert unknown.state == "rejected"
        assert kit_.hub.requests[-1]["error_code"] == "rights_denied"
        # the same types and name without the hub's mark: the local `within` check refuses as before
        kit_.hub.decisions.append(REJECTED)
        refused = await kit_.run(other, "subagent.request", {**SUBAGENT, "prompt": "o", "profile": "development"})
        assert refused.state == "rejected"
        assert (kit_.hub.requests[-1]["local_check"], kit_.hub.requests[-1]["error_code"]) == (
            "rejected",
            "rights_denied",
        )
        # a type outside the computed profile is still refused locally
        kit_.hub.decisions.append(REJECTED)
        outside = await kit_.run(sid, "task.set_title", TITLE)
        assert outside.state == "rejected"
        assert kit_.hub.requests[-1]["error_code"] == "rights_denied"

    run(rig, body)


def test_a_child_of_the_task_orchestrator_without_a_profile_gets_every_right(rig: Rig) -> None:
    """The hub answers `child_profile` null (every right) for a child the orchestrator session names no profile for:
    the runner keeps it, so the child does not fall back to its parent's computed profile."""

    async def body(env: Env) -> None:
        kit_ = await setup(env, executors={"subagent.request": ok})
        sid = await kit_.session()
        await _section(env, {sid: TASK_ORCHESTRATOR})
        kit_.hub.decisions.append({"state": "accepted", "child_session_id": CHILD, "child_profile": None})
        assert (await kit_.run(sid, "subagent.request", SUBAGENT)).state == "succeeded"
        assert "child_profile" not in kit_.hub.requests[-1]
        async with env.pool.connection() as conn:
            assert await state.effective(conn, CHILD, sid) is None
            assert await state.effective(conn, sid, None) == model.parse(TASK_ORCHESTRATOR)

    run(rig, body)


def test_only_the_hubs_mark_leaves_the_ceiling_to_the_hub() -> None:
    """Rule E-76: `children_at_hub` decides, never the name."""
    assert model.ceiling_at_hub(model.parse(TASK_ORCHESTRATOR))
    assert model.ceiling_at_hub(model.parse({**READ_ONLY, "children_at_hub": True}))
    assert not model.ceiling_at_hub(model.parse(NAMED_ONLY))
    assert not model.ceiling_at_hub(model.parse(READ_ONLY))
    assert not model.ceiling_at_hub(None)
    assert not hasattr(model, "TASK_ORCHESTRATOR")


def test_the_profile_carries_what_the_hub_decided() -> None:
    """`device_agent_profile`: the optional fields are read and kept (`as_json`, the stored form); the guest gets the
    withheld tools and the brief only when it knows them, never `children_at_hub`; anything else is refused."""
    found = model.parse(TASK_ORCHESTRATOR)
    assert found is not None
    assert (found.withheld_tools, found.brief, found.children_at_hub) == (
        ("Edit", "NotebookEdit", "Write"),
        "orchestrator_session",
        True,
    )
    assert found.as_json() == {**TASK_ORCHESTRATOR, "operations": sorted(ORCHESTRATING)}
    assert model.parse(found.as_json()) == found
    guest = {key: value for key, value in found.as_json().items() if key != "children_at_hub"}
    assert found.for_guest(applied=True) == guest
    plain = model.parse(NAMED_ONLY)
    assert plain is not None
    assert found.for_guest(applied=False) == plain.as_json()
    assert plain.as_json() == plain.for_guest(applied=True) == {**NAMED_ONLY, "operations": sorted(ORCHESTRATING)}
    for wrong in (
        {"withheld_tools": ["Read"]},
        {"withheld_tools": "Write"},
        {"brief": "other"},
        {"children_at_hub": False},
        {"other": 1},
    ):
        with pytest.raises(ValueError, match="profile"):
            model.parse({**NAMED_ONLY, **wrong})


def test_the_decision_with_a_child_profile() -> None:
    found = register.parse_decision({"state": "accepted", "child_session_id": CHILD, "child_profile": None})
    assert (found.child_profile, found.child_profile_named) == (None, True)
    found = register.parse_decision({"state": "accepted", "child_session_id": CHILD})
    assert found.child_profile_named is False
    with pytest.raises(ValueError, match="profile"):
        register.parse_decision({"state": "accepted", "child_profile": {"name": "x"}})
    with pytest.raises(ValueError, match="decision"):
        register.parse_decision({"state": "denied", "error_code": "rights_denied", "child_profile": None})
