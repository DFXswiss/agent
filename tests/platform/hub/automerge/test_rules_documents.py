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

from agent_hub.automerge import conditions, owners, rulesrelease
from agent_hub.automerge.conditions import Conditions, dispatch_wanted, first_missing, ready_wanted
from agent_hub.automerge.rules.paths import rules_document, rules_files
from tests.platform.hub.automerge.test_conditions import NONE, NOW, PASSING, broken, missing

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
        ({"rules_files": None, "rules_released": True}, "rules_mixed"),
        ({"rules_files": "later", "rules_released": True}, "rules_mixed"),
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


def test_the_release_meets_its_own_condition_and_no_other() -> None:
    released = broken(rules_files="only", rules_released=True)
    assert missing(released) is None
    for changes, reason in (
        ({"review2": "missing"}, "review2"),
        ({"checks": "failure"}, "checks"),
        ({"change_class": "none"}, "not_eligible"),
        ({"protected": True}, "protected_path"),
    ):
        assert missing(replace(released, **changes)) == reason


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
    for name, value in lists.items():
        named = {value} if isinstance(value, str) else set(value)
        assert named.isdisjoint(rulesrelease.REASONS), name


def test_both_reasons_are_conditions_of_the_merge() -> None:
    assert set(rulesrelease.REASONS) <= {name for name, _check in conditions.CHECKS}
    assert set(rulesrelease.REASONS) <= conditions.READY_WAITS
