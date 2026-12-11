"""U-HUB-profiles: the classes of the operation types against the contract, the built-in roles derived from them and
the rule "a child never has more than its parent" (ADR-094 sections 1 and 2)."""

from __future__ import annotations

import json

from agent_hub.operations.types import OPERATION_TYPES
from agent_hub.profiles import model
from agent_hub.profiles.model import BUILTIN, CLASSES, Profile, allows, from_json, invalid_operations, within
from agent_hub.profiles.store import intersect
from tests.platform.contracts.harness import CONTRACTS


def test_every_type_has_the_class_of_the_contract() -> None:
    data = json.loads((CONTRACTS / "ops" / "classes.json").read_text(encoding="utf-8"))
    assert data["types"] == dict(CLASSES)
    assert set(CLASSES) == OPERATION_TYPES
    assert set(CLASSES.values()) <= set(data["classes"]) == set(model.CLASS_NAMES)


# one type of every forbidden group of the owner's decision of 2026-12-01 (ADR-320 section 3)
FORBIDDEN_GROUPS = {
    "GitHub": ["github.create_issue", "github.create_pull_request", "github.merge", "review.verdict", "github.comment"],
    "workspace": ["github.checkout", "github.commit", "github.push"],
    "work VM, browser, tests, scans": ["workvm.request", "browser.open", "test.run", "security.report"],
    "mail and dfx.debug": ["mail.find", "dfx.debug"],
    "vault items": ["web.request"],
    "subagents": ["subagent.request", "subagent.instruct"],
    "questions as operations": ["human.question", "human.approval"],
    "task title": ["task.set_title"],
}


def test_the_orchestrator_allows_no_operation_type() -> None:
    """ADR-320 section 3: it only captures tasks and manages other sessions through its agent tool; every operation
    type is refused, one of every forbidden group checked by name, all of them by the empty set."""
    orchestrator = BUILTIN[model.ORCHESTRATOR]
    assert orchestrator.operations == frozenset()
    assert orchestrator.as_json() == {"name": "orchestrator", "operations": [], "reads": "all"}
    for types in FORBIDDEN_GROUPS.values():
        assert not any(allows(orchestrator, name) for name in types)
    assert not any(allows(orchestrator, name) for name in OPERATION_TYPES)
    # a child can never have more (ADR-094 section 1): every role is wider than the orchestrator
    assert not any(within(role, orchestrator) for name, role in BUILTIN.items() if name != model.ORCHESTRATOR)


def test_a_web_request_with_a_vault_item_is_a_write() -> None:
    """ADR-904 stage S1b: `web.request` may change things outside the platform (`POST`, `DELETE`), so it is of class
    `write` - the development role has it, the read-only, review and merge roles do not."""
    assert CLASSES["web.request"] == model.WRITE
    assert "web.request" in BUILTIN["development"].operations
    assert not any("web.request" in BUILTIN[name].operations for name in ("read_only", "review", "merge", "analysis"))


def test_roles_are_derived_from_the_classes() -> None:
    assert set(BUILTIN) == {"read_only", "development", "security", "review", "merge", "analysis", "orchestrator"}
    read_only = BUILTIN["read_only"].operations
    assert "github.get_pull_request" in read_only
    assert "subagent.request" in read_only
    assert not {"github.commit", "github.push", "test.run", "task.set_title"} & read_only
    development = BUILTIN["development"].operations
    assert {"github.commit", "github.create_pull_request", "test.run"} <= development
    assert all(CLASSES[name] != model.MERGE for name in development)
    assert "test.run" in BUILTIN["security"].operations
    assert "github.commit" not in BUILTIN["security"].operations
    assert "security.report" in BUILTIN["security"].operations
    assert "review.verdict" in BUILTIN["review"].operations
    assert "review.verdict" not in development
    assert "github.merge" in BUILTIN["merge"].operations
    assert not {"github.merge", "github.commit"} & BUILTIN["review"].operations
    assert all(item.reads == model.REACH_ALL for item in BUILTIN.values())


def test_no_profile_allows_everything_and_a_profile_its_types() -> None:
    assert all(allows(None, name) for name in OPERATION_TYPES)
    assert allows(BUILTIN["read_only"], "github.list_issues")
    assert not allows(BUILTIN["read_only"], "github.comment")


def test_within() -> None:
    narrow = Profile("narrow", frozenset({"github.get_issue"}), model.REACH_TASK)
    assert within(narrow, None)
    assert within(narrow, BUILTIN["read_only"])
    assert not within(BUILTIN["development"], BUILTIN["read_only"])
    wide_reads = Profile("wide", frozenset({"github.get_issue"}), model.REACH_ALL)
    assert not within(wide_reads, narrow)
    assert within(narrow, narrow)


def test_snapshots_round_trip_and_intersect() -> None:
    profile = Profile("x", frozenset({"github.get_issue", "github.checkout"}), model.REACH_WORKGROUP)
    assert profile.as_json() == {
        "name": "x",
        "operations": ["github.checkout", "github.get_issue"],
        "reads": "workgroup",
    }
    assert from_json(profile.as_json()) == profile
    assert from_json(None) is None
    assert intersect([]) is None
    other = Profile("y", frozenset({"github.get_issue", "github.comment"}), model.REACH_TASK)
    assert intersect([profile, other]) == Profile("x", frozenset({"github.get_issue"}), model.REACH_TASK)


def test_invalid_operations() -> None:
    assert invalid_operations(["github.comment", "nope.type", "github.get_issue", "x.y"]) == [1, 3]
