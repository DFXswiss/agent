"""U-HUB-automerge (ADR-4767): which files are rules documents, and that nothing lifts the two conditions on them.

The guard of the second part reads the code instead of a list: every switch of `Conditions` and every constant of the
deciding packages whose name says that it lifts conditions. A new grant, mode or release that starts to cover
`rules_mixed` or `rules_release` turns it red.

Red on the old state: no condition asked for the rules documents; a merge order, an owner or a class merged them."""

from __future__ import annotations

import importlib
import itertools
import pkgutil
from collections.abc import Iterator
from dataclasses import fields, replace
from typing import Any

import pytest

from agent_hub.automerge import conditions, owners, reads, rulesrelease, store
from agent_hub.automerge.conditions import Conditions, dispatch_wanted, first_missing, ready_wanted
from agent_hub.automerge.rules.paths import rules_document, rules_files
from tests.platform.hub.automerge.test_conditions import NONE, NOW, broken, missing

PACKAGES = (
    "agent_hub.automerge",
    "agent_hub.evaluation",
    "agent_hub.mergepolicy",
    "agent_hub.merging",
    "agent_hub.personacts",
    "agent_hub.release",
)


@pytest.mark.parametrize(
    "path", ["CONTRIBUTING.md", "REVIEW.md", "AGENTS.md", "rules/README.md", "rules/a/b.txt", "rules/x.yml"]
)
def test_rules_documents(path: str) -> None:
    assert rules_document(path) is True


@pytest.mark.parametrize(
    "path",
    [
        "docs/a38.md",
        "docs/CONTRIBUTING.md",
        "contributing.md",
        "CONTRIBUTING.md.bak",
        "CLAUDE.md",
        "README.md",
        "rules",
        "rules.md",
        "Rules/a.md",
        "src/rules/a.md",
        "rulesets/a.md",
        ".github/AGENTS.md",
    ],
)
def test_no_other_file_is_a_rules_document(path: str) -> None:
    assert rules_document(path) is False


def test_the_kind_of_a_changed_file_list() -> None:
    assert rules_files(["src/a.py"]) == "none"
    assert rules_files([]) == "none"
    assert rules_files(["REVIEW.md", "rules/a.md"]) == "only"
    assert rules_files(["REVIEW.md", "src/a.py"]) == "mixed"
    # a rename counts with both of its paths: a rules document moved out of or into its place is mixed
    assert rules_files(["docs/a.md", "rules/a.md"]) == "mixed"
    # a list that is cut or not read says nothing
    assert rules_files(None) is None


def every_switch() -> Iterator[Conditions]:
    """Every combination of the switches of `Conditions`, also of one a later change adds."""
    names = [field.name for field in fields(Conditions) if isinstance(field.default, bool)]
    assert {"merge_order", "self_merge"} <= set(names)
    for values in itertools.product((False, True), repeat=len(names)):
        yield Conditions(**dict(zip(names, values, strict=True)))  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("changes", "reason"),
    [
        ({"rules_files": "mixed"}, "rules_mixed"),
        ({"rules_files": "mixed", "rules_released": True}, "rules_mixed"),
        ({"rules_files": None, "rules_released": True}, "files_unread"),
        ({"rules_files": "later", "rules_released": True}, "files_unread"),
        ({"rules_files": "only"}, "rules_release"),
    ],
)
def test_no_switch_owner_admin_or_class_lifts_them(changes: dict[str, Any], reason: str) -> None:
    held = broken(**changes)
    for wanted in every_switch():
        for owner, admin, kind in itertools.product((False, True), (False, True), ("tests", "none", None)):
            facts = replace(held, from_owner=owner, from_admin=admin, change_class=kind)
            found = first_missing(facts, wanted, NOW, enabled=True, account=True)
            assert found is not None, (wanted, owner, admin, kind)
            # whatever else is lifted, what is left of a head that meets the rest is this reason
            if owner or (admin and kind == "tests"):
                assert found == reason, (wanted, owner, admin, kind)


MEMBERS: dict[str, Any] = {"from_admin": False, "change_class": "none"}
"""A pull request of no admin whose head is in no class."""


def test_the_release_lifts_its_own_condition_the_author_and_the_class() -> None:
    """As a merge order does, for exactly the released head: an admin decided on this change."""
    lifted: list[dict[str, Any]] = [{"from_admin": False}, {"change_class": "none"}, {"change_class": None}, MEMBERS]
    for changes in lifted:
        assert missing(broken(rules_files="only", rules_released=True, **changes)) is None, changes
    draft = broken(rules_files="only", rules_released=True, draft=True, **MEMBERS)
    assert ready_wanted(draft, NONE, NOW, missing(draft)) is True


def test_the_release_lifts_no_other_condition() -> None:
    """Every condition a released head breaks stays its reason, whoever opened it."""
    assert set(rulesrelease.LIFTED) == {"not_admin", "not_eligible"}
    held: list[tuple[dict[str, Any], str]] = [
        ({"open": False}, "closed"),
        ({"waits_for": True}, "waits_for"),
        ({"earlier_open": True}, "earlier_open"),
        ({"no_change_yet": True}, "no_change_yet"),
        ({"draft": True}, "draft"),
        ({"fork": True}, "fork"),
        ({"base_release": True}, "release_base"),
        ({"base_listed": False}, "base_not_allowed"),
        ({"draft_hold": "held"}, "draft_hold"),
        ({"guard": "failure"}, "guard"),
        ({"review1": "missing"}, "review1"),
        ({"review2": "missing"}, "review2"),
        ({"checks": "failure"}, "checks"),
        ({"migrations": "failure"}, "migrations"),
        ({"mergeable": False}, "not_mergeable"),
        ({"changes_requested": True}, "changes_requested"),
        ({"wording": False}, "pr_text"),
        ({"criteria": False}, "merge_criteria"),
        ({"protected": True}, "protected_path"),
        ({"merge_methods": ()}, "merge_method"),
    ]
    released = broken(rules_files="only", rules_released=True, **MEMBERS)
    for changes, reason in held:
        assert missing(replace(released, **changes)) == reason


@pytest.mark.parametrize(
    "changes",
    [
        {"rules_files": "only"},
        {"rules_files": "none", "rules_released": True},
        {"rules_files": "mixed", "rules_released": True},
        {"rules_files": None, "rules_released": True},
        {"rules_files": "only", "rules_released": "true"},
    ],
)
def test_nothing_but_the_release_of_rules_documents_alone_lifts_author_or_class(changes: dict[str, Any]) -> None:
    assert missing(broken(from_admin=False, **changes)) == "not_admin"
    assert missing(broken(change_class="none", **changes)) == "not_eligible"


def test_ready_and_the_light_checks_do_not_wait_for_them() -> None:
    """Only the merge waits: a rules pull request is reviewed and checked before its release, and a mixed one shows
    what is wrong with it at any time."""
    for changes in ({"rules_files": "mixed"}, {"rules_files": None}, {"rules_files": "only"}):
        draft = broken(draft=True, **changes)
        assert ready_wanted(draft, NONE, NOW, missing(draft)) is True, changes
        # a red or missing check is still named before them, so the hub starts the light checks
        light = broken(light_missing=True, checks="none", guard="missing", **changes)
        plain = replace(light, rules_files="none")
        assert dispatch_wanted(light, missing(light)) is dispatch_wanted(plain, missing(plain)), changes


def lifting() -> Iterator[tuple[str, Any]]:
    """Every module constant of the deciding packages whose name says that it lifts conditions."""
    for package in PACKAGES:
        root = importlib.import_module(package)
        for found in pkgutil.walk_packages(root.__path__, package + "."):
            module = importlib.import_module(found.name)
            for name, value in vars(module).items():
                if name.isupper() and "LIFT" in name:
                    yield f"{found.name}.{name}", value


def test_no_lifting_list_names_them() -> None:
    lists = dict(lifting())
    assert lists["agent_hub.automerge.owners.LIFTED"] is owners.LIFTED
    assert lists["agent_hub.automerge.rulesrelease.LIFTED"] is rulesrelease.LIFTED
    for name, value in lists.items():
        named = {value} if isinstance(value, str) else set(value)
        assert named.isdisjoint(rulesrelease.HELD), name


def test_both_reasons_are_conditions_of_the_merge() -> None:
    assert set(rulesrelease.REASONS) <= {name for name, _check in conditions.CHECKS}
    assert set(rulesrelease.REASONS) <= conditions.READY_WAITS


SHA = "a" * 40
STORED = store.State("waiting", "rules_release", "k", head_sha=SHA)
SEEN = reads.Read(mapped=True, listed=True, reader="ok", pull_read=True, head_sha=SHA, rules_released=False)


@pytest.mark.parametrize(
    ("state", "read", "holds"),
    [
        (STORED, SEEN, True),
        (replace(STORED, reason="rules_mixed"), SEEN, True),
        (replace(STORED, reason="protected_path"), SEEN, True),
        # a release ends only the wait for it
        (STORED, replace(SEEN, rules_released=True), False),
        (replace(STORED, reason="rules_mixed"), replace(SEEN, rules_released=True), True),
        (STORED, replace(SEEN, head_sha="b" * 40), False),
        (STORED, replace(SEEN, pull_read=False), False),
        (STORED, replace(SEEN, head_sha=None), False),
        (replace(STORED, head_sha=None), replace(SEEN, head_sha=None), False),
        (replace(STORED, reason="guard"), SEEN, False),
        (replace(STORED, state="stopped"), SEEN, False),
        (None, SEEN, False),
    ],
)
def test_what_the_files_hold_stays_known_only_for_the_same_head(
    state: store.State | None, read: reads.Read, holds: bool
) -> None:
    """`store._holds_rules`: a shown reason, never a condition; the conditions are read from fresh facts alone."""
    assert store._holds_rules(state, read) is holds
