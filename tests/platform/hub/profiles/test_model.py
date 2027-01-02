"""U-HUB-profiles: the classes of the operation types against the contract, the built-in roles derived from them and
the rule "a child never has more than its parent" (ADR-094 sections 1 and 2)."""

from __future__ import annotations

import json

from agent_hub.operations.types import OPERATION_TYPES
from agent_hub.profiles import model
from agent_hub.profiles.model import BUILTIN, CLASSES, RIGHTS, Profile, allows, from_json, invalid_operations, within
from agent_hub.profiles.store import intersect
from tests.platform.contracts.harness import CONTRACTS


def test_every_type_has_the_class_of_the_contract() -> None:
    data = json.loads((CONTRACTS / "ops" / "classes.json").read_text(encoding="utf-8"))
    assert data["types"] == dict(CLASSES)
    assert set(CLASSES) == OPERATION_TYPES
    assert set(CLASSES.values()) <= set(data["classes"]) == set(model.CLASS_NAMES)
    # a right is no operation type: it has a class, and only tools stand for it (ADR-912)
    assert data["rights"] == dict(RIGHTS) == {"browser.input": model.RUN}
    assert not set(RIGHTS) & OPERATION_TYPES
    assert set(model.RIGHT_NEEDS) == set(RIGHTS)
    assert set(model.RIGHT_NEEDS.values()) <= OPERATION_TYPES
    tools = data["tools"]
    assert {need for need in tools.values() if need not in ("read", "operation")} <= OPERATION_TYPES | set(RIGHTS)
    assert sorted(tool for tool, need in tools.items() if need == "browser.input") == [
        "browser_click",
        "browser_dialog",
        "browser_download",
        "browser_evaluate",
        "browser_hover",
        "browser_press",
        "browser_select",
        "browser_type",
        "browser_upload",
    ]


def test_the_right_browser_input_goes_with_the_class_run() -> None:
    """Every built-in role that opens the browser may act in it, as before ADR-912; the orchestrator, the analysis and
    the roles without `run` may not; a definition with the right but without `browser.open` is invalid."""
    for name, role in BUILTIN.items():
        if name in (model.ORCHESTRATOR, model.TASK_ORCHESTRATOR):
            assert "browser.input" not in role.operations
            continue
        assert (
            ("browser.input" in role.operations)
            == ("browser.open" in role.operations)
            == (model.RUN in model.ROLE_CLASSES[name])
        ), name
    assert invalid_operations(["browser.open", "browser.input"]) == []
    assert invalid_operations(["browser.input"]) == [0]
    assert invalid_operations(["github.get_issue", "browser.input", "browser.open"]) == []
    assert invalid_operations(["browser.input", "nope.type"]) == [0, 1]


# one type of every forbidden group (ADR-320 section 3, ADR-912, ADR-2807 section 3)
FORBIDDEN_GROUPS = {
    "pull requests, merges and reviews": [
        "github.create_pull_request",
        "github.create_branch",
        "github.merge",
        "review.verdict",
    ],
    "workflows of a session": ["github.rerun", "github.workflow_dispatch"],
    "workspace writes": ["github.commit", "github.push", "github.rebase", "github.merge_base"],
    "work VM, Mac, tests, scans": ["workvm.request", "mac.request", "test.run", "security.report"],
    "mail, dfx.debug, logs": ["mail.find", "dfx.debug", "loki.query"],
    "vault items": ["web.request"],
    "other reads beyond code and pages": ["github.bundle", "github.list_identities", "github.request_connection"],
    "deployments": ["cloudflare.pages_deploy", "cloudflare.pages_rollback"],
    "subagents": ["subagent.request", "subagent.instruct", "subagent.stop"],
    "questions and agreements as operations": ["human.question", "human.approval", "person.request"],
    "the task itself": ["task.set_title", "task.complete", "task.mode"],
    "tasks captured as an operation": ["task.capture"],
    "acting in the browser": ["browser.input"],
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
"""The lookups of ADR-912 section 1, spelled out once more so a change of the set fails here."""

ORCHESTRATOR_WRITES = {
    "github.comment",
    "github.create_issue",
    "github.update_issue",
    "github.update_pull_request",
}
"""The coordinating writes of ADR-2807 section 2, spelled out once more so a change of the set fails here."""

ORCHESTRATOR_NOTES = {"pull.note", "pull.note_list"}
"""The notes about a pull request (ADR-2925), spelled out once more so a change of the set fails here."""

ORCHESTRATOR_ONLY = {"github.release_rules"}
"""The release of a rules pull request passed on for the user (ADR-4767): no other built-in role has it."""


def test_the_orchestrator_allows_only_its_lookups_and_the_writes_of_its_mission() -> None:
    """ADR-320 section 3 as amended by ADR-912, ADR-2807 and ADR-2925: it captures tasks and manages other sessions
    through its agent tool, looks up code and web pages read only, coordinates pull requests and issues and writes notes
    about a pull request; every other operation type is refused, one of every forbidden group checked by name, all of
    them by the set."""
    orchestrator = BUILTIN[model.ORCHESTRATOR]
    allowed = ORCHESTRATOR_LOOKUPS | ORCHESTRATOR_WRITES | ORCHESTRATOR_NOTES | ORCHESTRATOR_ONLY
    assert ORCHESTRATOR_ONLY == model.ORCHESTRATOR_ONLY
    for name, role in BUILTIN.items():
        assert bool(ORCHESTRATOR_ONLY & role.operations) == (name == model.ORCHESTRATOR), name
    assert ORCHESTRATOR_LOOKUPS == model.ORCHESTRATOR_LOOKUPS
    assert ORCHESTRATOR_WRITES == model.ORCHESTRATOR_WRITES
    assert ORCHESTRATOR_NOTES == model.ORCHESTRATOR_NOTES
    assert orchestrator.operations == model.ORCHESTRATOR_OPERATIONS == allowed
    assert orchestrator.as_json() == {"name": "orchestrator", "operations": sorted(allowed), "reads": "all"}
    assert model.ORCHESTRATOR_OPERATIONS <= OPERATION_TYPES
    # every lookup reads: the GitHub types are of the class `read`; the only others open and close the browser
    assert {CLASSES[name] for name in ORCHESTRATOR_LOOKUPS if name.startswith("github.")} == {model.READ}
    assert {name for name in ORCHESTRATOR_LOOKUPS if not name.startswith("github.")} == {
        "browser.open",
        "browser.close",
    }
    for types in FORBIDDEN_GROUPS.values():
        assert not any(allows(orchestrator, name) for name in types), types
    assert {name for name in OPERATION_TYPES if allows(orchestrator, name)} == allowed
    assert {CLASSES[name] for name in ORCHESTRATOR_WRITES} == {model.WRITE}
    # its writes are coordinating ones: the session that coordinates a task and writes no code has every one of them
    assert ORCHESTRATOR_WRITES <= model.COORDINATION_WRITES
    forbidden_classes = {model.MERGE, model.REVIEW, model.SCAN, model.DELEGATE}
    assert not any(CLASSES[name] in forbidden_classes for name in allowed - ORCHESTRATOR_ONLY)
    # of the class that reaches a person or another task it has the note alone, no question and no request
    assert {name for name in allowed if CLASSES[name] == model.ASK} == {"pull.note"}
    # a child can never have more (ADR-094 section 1): every role is wider than the orchestrator
    assert not any(within(role, orchestrator) for name, role in BUILTIN.items() if name != model.ORCHESTRATOR)


def test_a_web_request_with_a_vault_item_is_a_write() -> None:
    """ADR-904 stage S1b: `web.request` may change things outside the platform (`POST`, `DELETE`), so it is of class
    `write` - the development role has it, the read-only, review and merge roles do not."""
    assert CLASSES["web.request"] == model.WRITE
    assert "web.request" in BUILTIN["development"].operations
    assert not any("web.request" in BUILTIN[name].operations for name in ("read_only", "review", "merge", "analysis"))


def test_writing_to_a_mailbox_is_a_write() -> None:
    """ADR-904 stage S2a: `mail.draft`, `mail.send` and `mail.label` change a mailbox, so they are of class `write` -
    the development role has them, the read-only, review and merge roles do not (reading stays `mail.find`)."""
    for name in ("mail.draft", "mail.send", "mail.label"):
        assert CLASSES[name] == model.WRITE
        assert name in BUILTIN["development"].operations
        assert not any(name in BUILTIN[role].operations for role in ("read_only", "review", "merge", "analysis"))


def test_roles_are_derived_from_the_classes() -> None:
    assert set(BUILTIN) == {
        "read_only",
        "development",
        "security",
        "review",
        "merge",
        "analysis",
        "orchestrator",
        "task_orchestrator",
    }
    read_only = BUILTIN["read_only"].operations
    assert "github.get_pull_request" in read_only
    assert "subagent.request" in read_only
    assert not {"github.commit", "github.push", "test.run", "task.set_title"} & read_only
    development = BUILTIN["development"].operations
    assert {"github.commit", "github.create_pull_request", "test.run"} <= development
    assert all({**CLASSES, **RIGHTS}[name] != model.MERGE for name in development)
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


def test_who_changes_pull_requests_orders_their_reviews() -> None:
    """The reviewer is the one child that may have more than its parent: the verdict, and only below a profile that
    opens or changes a pull request and starts children."""
    assert {name for name, role in BUILTIN.items() if model.orders_reviews(role)} == {"development"}
    assert set(model.CHANGES_A_PULL) | {model.VERDICT, model.STARTS_A_CHILD} <= OPERATION_TYPES
    for op_type in model.CHANGES_A_PULL:
        assert model.orders_reviews(Profile("x", frozenset({op_type, "subagent.request"}), model.REACH_ALL))
        assert not model.orders_reviews(Profile("x", frozenset({op_type}), model.REACH_ALL))
    development, review = BUILTIN["development"], BUILTIN["review"]
    assert not within(review, development)
    assert model.may_start(review, development)
    assert model.may_start(review, None)
    assert {name for name, role in BUILTIN.items() if model.may_start(role, development)} == {
        "read_only",
        "development",
        "review",
        "analysis",
    }
    for name in ("read_only", "security", "merge", "analysis"):
        assert not model.may_start(review, BUILTIN[name]), name
    same_types = Profile("other", review.operations, review.reads)
    assert not model.may_start(same_types, development)


def test_a_reviewer_keeps_the_verdict_and_nothing_else_beyond_its_parent() -> None:
    development, review, read_only = BUILTIN["development"], BUILTIN["review"], BUILTIN["read_only"]
    assert model.narrowed(review, None) == review
    assert model.narrowed(review, development) == review
    assert intersect([review, development]) == review
    assert model.VERDICT not in model.narrowed(review, read_only).operations
    # the name alone gives nothing: a snapshot without the verdict gets none
    bare = Profile("review", frozenset({"github.get_issue"}), model.REACH_TASK)
    assert model.narrowed(bare, development) == bare
    # a narrower level between the two takes it away, and a level below the reviewer does not bring it back
    assert intersect([review, read_only, development]) == Profile("review", read_only.operations, model.REACH_ALL)
    assert intersect([development, review, development]) == Profile(
        "development", development.operations & review.operations, model.REACH_ALL
    )


def test_invalid_operations() -> None:
    assert invalid_operations(["github.comment", "nope.type", "github.get_issue", "x.y"]) == [1, 3]
