"""Copied from tests/platform/hub/log/test_vectors_log.py.

CON-02 (log part) and CON-03: the log vector files are current, every negative vector fails with exactly its code,
the positive parts are reproduced, and the event kind matrix equals contracts/enums/event-kinds.json."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, cast

import pytest

from agent_runner.crypto import vectors as crypto_vectors
from agent_runner.crypto.encoding import parse_time
from agent_runner.crypto.errors import CODES, CryptoError
from agent_runner.crypto.log import catchup, events, platform, rotation, verify, wraps
from agent_runner.crypto.log import vectors as log_vectors
from agent_runner.crypto.log.batch import BatchResult
from agent_runner.crypto.log.entries import PLATFORM_TYPES, Head, check_extends

REPO_ROOT = Path(__file__).resolve().parents[5]
CONTRACTS = REPO_ROOT / "contracts"
VECTORS = CONTRACTS / "vectors"
FILES = ("log", "log-rotation", "log-wraps", "log-events", "platform-log")


def load(name: str) -> Any:
    return json.loads((VECTORS / f"{name}.json").read_text(encoding="utf-8"))


def context(data: dict[str, Any]) -> log_vectors.Context:
    return log_vectors.Context(data["logs"])


def all_invalid() -> list[tuple[str, dict[str, Any]]]:
    return [(name, case) for name in FILES for case in load(name)["invalid"]]


def test_log_sections_are_discovered_and_current() -> None:
    sections = crypto_vectors.discover(CONTRACTS / "tools")
    names = [section.name for section in sections]
    for name in FILES:
        assert name in names
    assert crypto_vectors.stale(VECTORS, [s for s in sections if s.name in FILES]) == []


def test_log_generator_is_deterministic() -> None:
    for section in log_vectors.SECTIONS:
        assert crypto_vectors.render(section) == (VECTORS / f"{section.name}.json").read_text(encoding="utf-8")


@pytest.mark.parametrize(("file", "case"), all_invalid(), ids=lambda value: value if isinstance(value, str) else "")
def test_con02_log_negative_vectors(file: str, case: dict[str, Any]) -> None:
    assert case["error"] in CODES
    with pytest.raises(CryptoError) as refused:
        context(load(file)).run(case["op"], case["args"])
    assert refused.value.code == case["error"]
    assert refused.value.__context__ is None


def test_con02_every_log_code_has_a_vector() -> None:
    codes = {case["error"] for _, case in all_invalid()}
    log_codes = {
        "seq_conflict",
        "log_empty",
        "log_chain",
        "log_genesis",
        "log_accept",
        "log_agent",
        "log_signature",
        "log_rights",
        "log_epoch",
        "log_type",
        "log_rollback",
        "log_fork",
        "invite_not_in_log",
        "invite_consumed",
        "invite_expired",
        "invite_revoked",
        "author_not_writer",
        "last_admin",
        "rotation_required",
        "wrap_unauthorized",
        "kind_not_allowed",
        "epoch_stale",
        "event_conflict",
        "platform_root_mismatch",
    }
    assert log_codes <= codes


def test_con02_one_broken_variant_per_rule() -> None:
    names = {case["name"] for case in load("log")["invalid"]}
    for rule in ("L1", "L2", "L3", "L4", "L5", "L6", "L7", "L8", "L9", "L10"):
        assert any(name.startswith(rule + "_") for name in names), rule
    platform_names = {case["name"] for case in load("platform-log")["invalid"]}
    for rule in ("P1", "P2", "P3", "P4"):
        assert any(name.startswith(rule + "_") for name in platform_names), rule


def test_con02_log_valid_chain_and_projections() -> None:
    data = load("log")
    ctx = context(data)
    log = ctx.log({**data["valid"], "founder": data["founder"]})
    assert [{"seq": s.seq, "hash": s.head} for s in log.states] == data["valid"]["heads"]
    assert [s.projection() for s in log.states] == data["valid"]["projections"]
    types = {cast(dict[str, Any], entry["body"])["type"] for entry in log.entries}
    assert types == {
        "genesis",
        "invite",
        "invite_revoke",
        "accept",
        "role",
        "wg_create",
        "wg_archive",
        "grant",
        "ungrant",
        "device_assign",
        "device_unassign",
        "remove",
        "rotate",
    }
    for case in data["extends"]:
        check_extends(Head(case["head"]["seq"], case["head"]["hash"]), ctx.entries(case))
    for case in data["excluded"]:
        state = ctx.platform({"platform": case["platform"]})
        assert state is not None
        assert sorted(state.excluded(ctx.log({**case, "founder": data["founder"]}).state)) == case["excluded"]
    for case in data["lh"]["needs_refresh"]:
        assert verify.needs_refresh(log, case["lh"]) is case["refresh"]


def test_orgwide_log_assigns_every_workgroup() -> None:
    """ADR-075: a device assigned to the organization reads every workgroup, also a later one; ending the
    organization assignment keeps its explicit assignment; `remove` ends both."""
    data = load("log")
    ctx = context(data)
    orgwide = data["orgwide"]
    log = ctx.log({**orgwide, "founder": data["founder"]})
    assert [{"seq": s.seq, "hash": s.head} for s in log.states] == orgwide["heads"]
    assert [s.projection() for s in log.states] == orgwide["projections"]
    assert [
        {device: s.device_wgs(device) for device in expected}
        for s, expected in zip(log.states, orgwide["device_wgs"], strict=True)
    ] == orgwide["device_wgs"]
    types = {cast(dict[str, Any], entry["body"])["type"] for entry in log.entries}
    assert {"device_assign_org", "device_unassign_org"} <= types
    after_create = log.states[5]
    device = str(cast(dict[str, Any], log.entries[4]["body"])["device"])
    assert after_create.org_assigned(device)
    assert after_create.can_read(device, "wg", after_create.default_wg)
    assert not log.states[6].org_assigned(device)


def test_platform_device_joins_by_itself() -> None:
    """ADR-471 (E-50): a certified platform device assigns itself to the organization with its own certified key and
    reads every workgroup, also a later one; after an admin took it out it stays a principal without workgroups and
    may join again by itself, until an admin's own assignment ends its own join."""
    data = load("log")
    ctx = context(data)
    joined = data["platform_join"]
    log = ctx.log({**joined, "founder": data["founder"]})
    assert [{"seq": s.seq, "hash": s.head} for s in log.states] == joined["heads"]
    assert [s.projection() for s in log.states] == joined["projections"]
    assert [
        {device: s.device_wgs(device) for device in expected}
        for s, expected in zip(log.states, joined["device_wgs"], strict=True)
    ] == joined["device_wgs"]
    body = cast(dict[str, Any], log.entries[2]["body"])
    device = str(body["device"])
    assert body["by"] == device
    assert verify.platform_join(log.states[1], body)
    assert not verify.platform_join(log.states[2], body)  # assigned
    assert verify.platform_join(log.states[8], body)  # taken out by an admin: it joins again by itself (seq 9)
    assert cast(dict[str, Any], log.entries[9]["body"])["by"] == device
    assert log.states[9].org_assigned(device)
    assert log.states[9].member(device) == log.states[8].member(device)  # the same principal, the same keys
    assert not verify.platform_join(log.states[11], body)  # an admin's own assignment ended its own join
    assert log.states[3].org_assigned(device)
    assert log.states[3].can_read(device, "wg", str(cast(dict[str, Any], log.entries[3]["body"])["wg"]))
    assert log.states[3].can_read(device, "org", log.states[3].org)
    assert not log.states[4].org_assigned(device)
    assert log.states[4].member(device) is not None
    assert log.states[4].device_wgs(device) == []
    names = {case["name"] for case in data["invalid"]}
    assert {
        "platform_join_wrong_key",
        "platform_join_other_certification",
        "platform_join_without_platform_seq",
        "platform_join_without_platform_state",
        "platform_join_while_assigned",
        "platform_join_after_admin_removed_it",
        "platform_join_after_admin_assignment",
        "platform_join_again_under_another_certification",
        "platform_join_without_platform_access",
        "platform_join_decertified",
    } <= names


def test_con02_platform_log_valid() -> None:
    data = load("platform-log")
    log = platform.verify_platform_log(data["logs"]["platform"], data["root"])
    assert [{"seq": s.seq, "hash": s.head} for s in log.states] == data["valid"]["heads"]
    assert [s.projection() for s in log.states] == data["valid"]["projections"]
    assert {cast(dict[str, Any], e["body"])["type"] for e in log.entries} == PLATFORM_TYPES
    for case in data["valid"]["platform_access"]:
        state = log.states[case["count"] - 1]
        assert state.platform_access(case["org"], case["private"]) is case["access"]


def test_a_device_certified_with_three_counters_verifies() -> None:
    """Both forms of the signed capacity verify: the former one with the slot counters in the log above, the one
    without them here; a mixed form is refused (contracts/changes/VM-SLOTS.md)."""
    data = load("platform-log")
    three = data["three_counters"]
    log = platform.verify_platform_log(three["entries"], data["root"])
    assert [{"seq": s.seq, "hash": s.head} for s in log.states] == three["heads"]
    assert [s.projection() for s in log.states] == three["projections"]
    now = {"vm_memory_budget_mib", "vm_memory_used_mib", "pool_ready"}
    assert set(cast(dict[str, Any], log.entries[2]["body"])["capacity"]) == now
    former = cast(dict[str, Any], data["logs"]["platform"][2]["body"])["capacity"]
    assert set(former) == now | {"vm_slots_total", "vm_slots_free"}
    refused = {case["name"]: case["error"] for case in data["invalid"]}
    assert refused["certify_capacity_total_only"] == refused["certify_capacity_free_only"] == "header_invalid"


def test_con02_rotation_cases_and_batches() -> None:
    data = load("log-rotation")
    ctx = context(data)
    seen = set()
    for case in data["cases"]:
        args = {"log": case["log"], "founder": data["founder"], "platform": data["platform"]}
        before = ctx.log(args)
        after = verify.apply(before.state, case["entry"], founder=data["founder"], platform=ctx.platform(args))
        assert rotation.entry_subject(case["entry"]["body"]) == case["subject"]
        required = rotation.required_set(before.state, after, case["subject"])
        assert rotation.as_json(required) == case["required"], case["name"]
        body = case["entry"]["body"]
        assert sorted(rotation.losers(before.state, body)) == case["losers"], case["name"]
        assert rotation.as_json(rotation.lost(before.state, after, body)) == case["lost"], case["name"]
        assert rotation.self_owed(before.state, body) is case["self_owed"], case["name"]
        seen.add(case["entry"]["body"]["type"])
    assert seen >= {
        "remove",
        "ungrant",
        "device_unassign",
        "accept",
        "grant",
        "role",
        "rotate",
        "wg_create",
        "agent_add",
    }
    for case in data["batches"]:
        result = cast(BatchResult, ctx.run("check_batch", case["args"]))
        assert rotation.as_json(result.required) == case["required"]
        assert rotation.as_json(result.log.state.pending) == case["pending"]
        assert result.log.head.to_json() == case["head"]


def test_con02_wrap_cases_and_catch_up() -> None:
    data = load("log-wraps")
    ctx = context(data)
    for case in data["valid"]:
        ctx.run("check_wrap", case["args"])
    for case in data["cred_valid"]:
        ctx.run("check_cred_wrap", case["args"])
    log = ctx.log({**data["valid"][0]["args"]})
    existing = [
        wraps.WrapSlot(s["scope"], s["scope_id"], s["epoch"], s["recipient_id"]) for s in data["catch_up"]["existing"]
    ]
    for plan in data["catch_up"]["plans"]:
        missing = catchup.missing_wraps(log, plan["wrapper"], existing, plan["excluded"])
        assert [slot.to_json() for slot in missing] == plan["missing"]
    cred_existing = [
        wraps.WrapSlot(s["scope"], s["scope_id"], s["epoch"], s["recipient_id"])
        for s in data["cred_catch_up"]["existing"]
    ]
    for plan in data["cred_catch_up"]["plans"]:
        missing = catchup.missing_cred_wraps(
            [log], plan["owner"], plan["wrapper"], current_epoch=plan["current_epoch"], existing=cred_existing
        )
        assert [slot.to_json() for slot in missing] == plan["missing"]
    org_existing = [
        wraps.WrapSlot(s["scope"], s["scope_id"], s["epoch"], s["recipient_id"])
        for s in data["org_cred_catch_up"]["existing"]
    ]
    for plan in data["org_cred_catch_up"]["plans"]:
        missing = catchup.missing_cred_wraps(
            [log], plan["owner"], plan["wrapper"], current_epoch=plan["current_epoch"], existing=org_existing
        )
        assert [slot.to_json() for slot in missing] == plan["missing"]


def test_con02_event_cases() -> None:
    data = load("log-events")
    ctx = context(data)
    for case in data["valid"]:
        header, _rule = cast(tuple[dict[str, Any], events.KindRule], ctx.run("check_event", case["args"]))
        assert header["id"] == case["args"]["event"]["header"]["id"]
    for case in data["hub_valid"]:
        ctx.run("check_event_hub", case["args"])
    assert events.check_replay(data["replay"]["stored"], data["replay"]["incoming"]) is data["replay"]["replayed"]
    assert data["grace_seconds"] == 600
    assert parse_time(data["hub_valid"][2]["args"]["now"]) > parse_time(data["hub_valid"][2]["args"]["rotated_at"])


def test_con03_event_kind_matrix_equals_contract() -> None:
    contract = json.loads((CONTRACTS / "enums" / "event-kinds.json").read_text(encoding="utf-8"))
    contract.pop("description")
    assert events.matrix() == contract
    assert load("log-events")["matrix"] == contract


def test_generator_refuses_a_vector_with_another_code() -> None:
    data = load("log")
    ctx = context(data)
    case = data["invalid"][0]
    with pytest.raises(RuntimeError, match="instead of log_chain"):
        ctx.negative("x", case["op"], case["args"], "log_chain")
    valid = {"log": data["valid"]["log"], "founder": data["founder"], "platform": data["valid"]["platform"]}
    with pytest.raises(RuntimeError, match="no error"):
        ctx.negative("y", "verify_log", valid, "log_chain")


def test_agents_log_valid_chain_and_projections() -> None:
    """ADR-082: the agents log (genesis and accept through agents, agent_add by the user and by the agent itself,
    replacement, removal with the user and return) reproduces its heads and projections."""
    data = load("log")
    ctx = context(data)
    section = data["agents_valid"]
    log = ctx.log({**section, "founder": data["founder"]})
    assert [{"seq": s.seq, "hash": s.head} for s in log.states] == section["heads"]
    assert [s.projection() for s in log.states] == section["projections"]
    bodies = [cast(dict[str, Any], entry["body"]) for entry in log.entries]
    assert {"agent_add", "genesis", "accept"} <= {body["type"] for body in bodies}
    assert "agent" in bodies[0]
    members = {m["principal_id"]: m for m in section["projections"][-1]["members"]}
    assert {m["kind"] for m in members.values()} == {"user", "device", "agent"}
    assert all(("parent" in m) is (m["kind"] == "agent") for m in members.values())


def test_alongside_log_valid_chain_projections_and_readers() -> None:
    """ADR-432: the log with several agents per user reproduces its heads and projections, its revoked agents and
    the credential readers of its final state."""
    data = load("log")
    ctx = context(data)
    section = data["alongside_valid"]
    log = ctx.log({**section, "founder": data["founder"]})
    assert [{"seq": s.seq, "hash": s.head} for s in log.states] == section["heads"]
    assert [s.projection() for s in log.states] == section["projections"]
    assert sorted(wraps.revoked_agents([log.state])) == section["revoked_agents"]
    for user, readers in section["cred_readers"].items():
        assert sorted(wraps.cred_readers([log.state], user)) == readers
    active = [m for m in section["projections"][4]["members"] if m.get("parent") and m["removed_seq"] is None]
    assert len({m["parent"] for m in active}) < len(active)  # a user with several active agents
    other = ctx.log({**section["other"], "founder": data["founder"]})  # a second org of the same user
    assert [{"seq": s.seq, "hash": s.head} for s in other.states] == section["other"]["heads"]
    assert sorted(wraps.revoked_agents([log.state, other.state])) == section["other"]["revoked_agents"]
    # an agent of the older form that comes back `alongside` keeps its mark: the agent it replaced stays superseded
    returning = ctx.log({**section["returning"], "founder": data["founder"]})
    assert [{"seq": s.seq, "hash": s.head} for s in returning.states] == section["returning"]["heads"]
    assert sorted(wraps.revoked_agents([returning.state])) == section["returning"]["revoked_agents"]
    back = next(p for p in returning.state.principals.values() if p.parent is not None and p.joined_seq == 16)
    assert not back.alongside
    assert len(section["returning"]["revoked_agents"]) == 2
    # agents added `alongside` that come back `alongside` keep that mark: neither supersedes the other
    rejoining = ctx.log({**section["rejoining"], "founder": data["founder"]})
    assert [{"seq": s.seq, "hash": s.head} for s in rejoining.states] == section["rejoining"]["heads"]
    assert sorted(wraps.revoked_agents([rejoining.state])) == section["rejoining"]["revoked_agents"] == []
    returned = [p for p in rejoining.state.principals.values() if p.parent is not None and p.joined_seq >= 6]
    assert len(returned) == 2
    assert all(p.alongside and p.removed_seq is None for p in returned)


def test_access_log_valid_chain_and_projections() -> None:
    """ADR-4880: the log that names the kind of access of its agents reproduces its heads and projections; an agent
    without a kind proves none."""
    data = load("log")
    ctx = context(data)
    section = data["access_valid"]
    log = ctx.log({**section, "founder": data["founder"]})
    assert [{"seq": s.seq, "hash": s.head} for s in log.states] == section["heads"]
    assert [s.projection() for s in log.states] == section["projections"]
    kinds = [
        {p.id: p.access for p in state.principals.values() if p.parent is not None}
        for state in (log.states[0], log.state)
    ]
    assert list(kinds[0].values()) == [None]
    assert sorted(cast(str, kind) for kind in kinds[1].values()) == ["full", "full", "session", "session"]
    refused = [case for case in data["invalid"] if case["name"].startswith("access_")]
    assert len(refused) == 15


def test_agent_wrap_cases_cred_readers_and_catch_up() -> None:
    data = load("log-wraps")
    ctx = context(data)
    section = data["agents"]
    for case in section["valid"]:
        ctx.run("check_wrap", case["args"])
    for case in section["cred_valid"]:
        ctx.run("check_cred_wrap", case["args"])
    for case in section["cred_readers"]:
        assert ctx.run("cred_readers", case) == case["readers"]
    for case in section["revoked_agents"]:
        assert ctx.run("revoked_agents", case) == case["revoked"]
    assert section["revoked_agents"][0]["revoked"] != section["revoked_agents"][2]["revoked"]
    founder = data["founder"]
    for name, plans in (("catch_up", section["catch_up"]), ("admin_catch_up", section["admin_catch_up"])):
        log = ctx.log({"log": plans["log"], "founder": founder})
        existing = [wraps.WrapSlot(s["scope"], s["scope_id"], s["epoch"], s["recipient_id"]) for s in plans["existing"]]
        for plan in plans["plans"]:
            missing = catchup.missing_wraps(log, plan["wrapper"], existing)
            assert [slot.to_json() for slot in missing] == plan["missing"], name
    log = ctx.log({"log": section["catch_up"]["log"], "founder": founder})
    cred = section["cred_catch_up"]
    cred_existing = [wraps.WrapSlot(s["scope"], s["scope_id"], s["epoch"], s["recipient_id"]) for s in cred["existing"]]
    for plan in cred["plans"]:
        missing = catchup.missing_cred_wraps(
            [log], plan["owner"], plan["wrapper"], current_epoch=plan["current_epoch"], existing=cred_existing
        )
        assert [slot.to_json() for slot in missing] == plan["missing"]


def test_only_its_user_revokes_an_agent_everywhere_and_catch_up_starts_at_the_current_membership() -> None:
    """ADR-082 section 9.1: a removal by an admin ends the agent's membership in that org only; a removal by its user
    revokes it in every log. Catch-up gives an agent no epoch from before its user's current membership."""
    data = load("log-wraps")
    ctx = context(data)
    section = data["agents"]["revocation"]
    for case in section["cred_readers"]:
        assert ctx.run("cred_readers", case) == case["readers"]
    for case in section["revoked_agents"]:
        assert ctx.run("revoked_agents", case) == case["revoked"]
    assert section["revoked_agents"][0]["revoked"] == []
    assert section["revoked_agents"][1]["revoked"] != []
    for case in section["cred_valid"]:
        ctx.run("check_cred_wrap", case["args"])
    plans = section["rejoin_catch_up"]
    log = ctx.log({"log": plans["log"], "founder": data["founder"]})
    existing = [wraps.WrapSlot(s["scope"], s["scope_id"], s["epoch"], s["recipient_id"]) for s in plans["existing"]]
    for plan in plans["plans"]:
        missing = catchup.missing_wraps(log, plan["wrapper"], existing)
        assert [slot.to_json() for slot in missing] == plan["missing"]
        assert all(slot.epoch > 1 for slot in missing)


def test_agent_event_cases() -> None:
    data = load("log-events")
    ctx = context(data)
    for case in data["agents"]["valid"]:
        header, rule = cast(tuple[dict[str, Any], events.KindRule], ctx.run("check_event", case["args"]))
        assert header["id"] == case["args"]["event"]["header"]["id"]
        assert "user" in rule.authors
    for case in data["agents"]["hub_valid"]:
        ctx.run("check_event_hub", case["args"])


def test_support_log_valid_chain_and_projections() -> None:
    """ADR-096: releases to support (read, write, revoked with rotation, archived) reproduce heads and projections."""
    data = load("log")
    ctx = context(data)
    section = data["support_valid"]
    log = ctx.log({**section, "founder": data["founder"]})
    assert [{"seq": s.seq, "hash": s.head} for s in log.states] == section["heads"]
    assert [s.projection() for s in log.states] == section["projections"]
    final = log.state
    assert final.support_release(log.state.default_wg) is None
    assert {wg: access for wg, (access, _seq) in final.support.items()} == dict.fromkeys(final.support, "write")
    assert "support" not in section["projections"][7]
    assert section["projections"][8]["support"][0]["access"] == "read"


def test_support_roster_and_authors_from_the_platform_log() -> None:
    """ADR-096: the roster holds persons with an active role and their bound certification; the authors keep every
    person ever bound (history), with the keys of that certification."""
    data = load("log-wraps")
    ctx = context(data)
    ids = {name: who["id"] for name, who in data["identities"].items()}
    full = ctx.platform(
        {
            "platform": {
                "name": "platform",
                "count": log_vectors.SUPPORT_ROLES_COUNT,
                "root": data["identities"]["root"]["sig"],
            }
        }
    )
    left = ctx.platform(
        {
            "platform": {
                "name": "platform",
                "count": log_vectors.SUPPORT_LEFT_COUNT,
                "root": data["identities"]["root"]["sig"],
            }
        }
    )
    assert full is not None
    assert left is not None
    assert sorted(full.support_roster()) == sorted([ids["sam"], ids["tom"], ids["dave"]])
    assert sorted(left.support_roster()) == sorted([ids["sam"], ids["dave"]])
    assert sorted(left.support_authors()) == sorted([ids["sam"], ids["tom"], ids["dave"]])
    assert left.support_authors()[ids["tom"]].sig == data["identities"]["tom"]["sig"]
    assert left.projection()["support"] == sorted([ids["sam"], ids["dave"]])
    assert ctx.roster({}) == {}
    assert ctx.authors({}) == {}


def test_support_wrap_cases_and_catch_up() -> None:
    data = load("log-wraps")
    ctx = context(data)
    section = data["support"]
    for case in section["valid"]:
        slot = cast(wraps.WrapSlot, ctx.run("check_wrap", case["args"]))
        assert slot.recipient == case["args"]["wrap"]["recipient_id"]
    plans = section["catch_up"]
    args = {"log": plans["log"], "founder": data["founder"], "platform": plans["platform"]}
    log = ctx.log(args)
    roster = ctx.roster(args)
    existing = [wraps.WrapSlot(s["scope"], s["scope_id"], s["epoch"], s["recipient_id"]) for s in plans["existing"]]
    for plan in plans["plans"]:
        missing = catchup.missing_wraps(log, plan["wrapper"], existing, plan["excluded"], roster)
        assert [slot.to_json() for slot in missing] == plan["missing"]
    # every roster person gets every epoch of every released workgroup, a support person wraps nothing
    by_alice = {(s["scope_id"], s["recipient_id"]) for s in plans["plans"][0]["missing"]}
    assert all(
        (wg, person) in by_alice
        for wg in log.state.support
        for person in roster
        if (wg, person) != (plans["existing"][1]["scope_id"], plans["existing"][1]["recipient_id"])
    )
    assert plans["plans"][3]["missing"] == []


def test_support_rotation_batches() -> None:
    data = load("log-rotation")
    ctx = context(data)
    cases = {case["name"]: case for case in data["batches"]}
    revoked = cases["support_revoke_with_rotation"]
    result = cast(BatchResult, ctx.run("check_batch", revoked["args"]))
    assert rotation.as_json(result.required) == revoked["required"] != []
    granted = cases["support_grant_with_wraps_to_support"]
    result = cast(BatchResult, ctx.run("check_batch", granted["args"]))
    assert len(result.wraps) == 2
    assert granted["required"] == []


def test_support_event_cases() -> None:
    data = load("log-events")
    ctx = context(data)
    for case in data["support"]["valid"]:
        header, _rule = cast(tuple[dict[str, Any], events.KindRule], ctx.run("check_event", case["args"]))
        assert header["id"] == case["args"]["event"]["header"]["id"]
    for case in data["support"]["hub_valid"]:
        ctx.run("check_event_hub", case["args"])
    assert {"prompt", "whiteboard.entry", "whiteboard.edit", "whiteboard.delete"} == events.SUPPORT_KINDS
