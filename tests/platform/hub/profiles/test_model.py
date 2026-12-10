"""U-HUB-profiles: the classes of the operation types against the contract, the built-in roles derived from them and
the rule "a child never has more than its parent" (ADR-094 sections 1 and 2)."""

from __future__ import annotations

import json

from agent_hub.operations.types import OPERATION_TYPES
from agent_hub.profiles import model
from agent_hub.profiles.model import BUILTIN, CLASSES, Profile, allows, from_json, invalid_operations, within
from agent_hub.profiles.store import intersect
from agent_runner.profiles import model as runner_model
from tests.platform.contracts.harness import CONTRACTS


def test_every_type_has_the_class_of_the_contract() -> None:
    data = json.loads((CONTRACTS / "ops" / "classes.json").read_text(encoding="utf-8"))
    assert data["types"] == dict(CLASSES)
    assert set(CLASSES) == OPERATION_TYPES
    assert set(CLASSES.values()) <= set(data["classes"]) == set(model.CLASS_NAMES)


# one type of every forbidden group of the owner's decisions of 2026-12-01 and 2026-12-10 (ADR-320 section 3, ADR-912)
FORBIDDEN_GROUPS = {
    "GitHub writes": [
        "github.create_issue",
        "github.create_pull_request",
        "github.merge",
        "review.verdict",
        "github.comment",
        "github.update_issue",
        "github.update_pull_request",
        "github.rerun",
        "github.create_branch",
    ],
    "workspace writes": ["github.commit", "github.push", "github.rebase", "github.merge_base"],
    "work VM, Mac, tests, scans": ["workvm.request", "mac.request", "test.run", "security.report"],
    "mail, dfx.debug, logs": ["mail.find", "dfx.debug", "loki.query"],
    "other reads beyond code and pages": ["github.bundle", "github.list_identities", "github.request_connection"],
    "deployments": ["cloudflare.pages_deploy", "cloudflare.pages_rollback"],
    "subagents": ["subagent.request", "subagent.instruct", "subagent.stop"],
    "questions and agreements as operations": ["human.question", "human.approval", "person.request"],
    "the task itself": ["task.set_title", "task.complete", "task.mode"],
}

ORCHESTRATOR_LOOKUPS = {
    "browser.close",
    "browser.open",
    "github.checkout",
    "github.get_checks",
    "github.get_issue",
    "github.get_job_logs",
    "github.get_pull_request",
    "github.list_commits",
    "github.list_issues",
    "github.list_pull_requests",
    "github.list_repositories",
    "github.list_reviews",
}
"""The owner's decision of 2026-12-10 (ADR-912 section 1), spelled out once more so a change of the set fails here."""


def test_the_orchestrator_allows_only_its_read_only_lookups() -> None:
    """ADR-320 section 3 as amended by ADR-912: it captures tasks and manages other sessions through its agent tool and
    looks up code and web pages read only; every other operation type is refused, one of every forbidden group checked
    by name, all of them by the set."""
    orchestrator = BUILTIN[model.ORCHESTRATOR]
    assert orchestrator.operations == model.ORCHESTRATOR_OPERATIONS == ORCHESTRATOR_LOOKUPS
    assert orchestrator.as_json() == {
        "name": "orchestrator",
        "operations": sorted(ORCHESTRATOR_LOOKUPS),
        "reads": "all",
    }
    assert model.ORCHESTRATOR_OPERATIONS <= OPERATION_TYPES
    # every lookup reads: the GitHub types are of the class `read`; the only others open and close the browser
    assert {CLASSES[name] for name in ORCHESTRATOR_LOOKUPS if name.startswith("github.")} == {model.READ}
    assert {name for name in ORCHESTRATOR_LOOKUPS if not name.startswith("github.")} == {
        "browser.open",
        "browser.close",
    }
    for types in FORBIDDEN_GROUPS.values():
        assert not any(allows(orchestrator, name) for name in types), types
    assert {name for name in OPERATION_TYPES if allows(orchestrator, name)} == ORCHESTRATOR_LOOKUPS
    forbidden_classes = {model.WRITE, model.MERGE, model.REVIEW, model.SCAN, model.DELEGATE, model.ASK}
    assert not any(CLASSES[name] in forbidden_classes for name in ORCHESTRATOR_LOOKUPS)
    # a child can never have more (ADR-094 section 1): every role is wider than the orchestrator
    assert not any(within(role, orchestrator) for name, role in BUILTIN.items() if name != model.ORCHESTRATOR)


def test_the_runner_holds_the_same_orchestrator_lookups() -> None:
    """The runner's copy decides whether a session is the hosted orchestrator (pool and Telegram, ADR-912 section 3)."""
    assert runner_model.ORCHESTRATOR_OPERATIONS == model.ORCHESTRATOR_OPERATIONS
    assert runner_model.ORCHESTRATOR == model.ORCHESTRATOR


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
