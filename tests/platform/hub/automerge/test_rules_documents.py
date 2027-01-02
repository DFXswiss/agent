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
from pathlib import Path
from typing import Any

import pytest

from agent_hub.automerge import conditions, hubfacts, owners, rulesrelease
from agent_hub.automerge.conditions import Conditions, dispatch_wanted, first_missing, ready_wanted
from agent_hub.automerge.rules.paths import rules_document, rules_files
from tests.platform.hub.automerge.test_conditions import NONE, NOW, broken, missing
from tests.platform.hub.mergepolicy.corpus import REPOS, Repo

ROOT = Path(__file__).resolve().parents[4]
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
        "NOTES.md",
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


@pytest.mark.parametrize(
    ("files", "kind"),
    [
        (None, None),
        ([], "none"),
        ([{"filename": "REVIEW.md", "status": "modified"}], "only"),
        ([{"filename": "REVIEW.md", "status": "modified"}, {"filename": "src/a.py", "status": "added"}], "mixed"),
        # a rename counts with its old path as well
        ([{"filename": "docs/a.md", "previous_filename": "rules/a.md", "status": "renamed"}], "mixed"),
        ([{"filename": "rules/b.md", "previous_filename": "docs/b.md", "status": "renamed"}], "mixed"),
        ([{"filename": "rules/b.md", "previous_filename": "rules/a.md", "status": "renamed"}], "only"),
        ([{"filename": "docs/b.md", "previous_filename": "docs/a.md", "status": "renamed"}], "none"),
        # what GitHub left out is not known, whatever the other entries are
        ([{"filename": "docs/a.md", "status": "renamed"}], None),
        ([{"filename": "docs/a.md", "previous_filename": "", "status": "renamed"}], None),
        ([{"filename": "src/a.py", "status": "modified"}, {"status": "modified"}], None),
        ([{"filename": None, "status": "modified"}], None),
        ([{"filename": "", "status": "modified"}], None),
    ],
)
def test_the_kind_of_githubs_file_entries(files: list[dict[str, Any]] | None, kind: str | None) -> None:
    assert hubfacts.rules_files(files) == kind


CONFIG = Repo("DFXswiss/agent", "develop", "DFXswiss__agent.json", None).config()
"""A trusted configuration whose release path is `develop` -> `staging` -> `main`."""
DIRECT = next(repo for repo in REPOS if repo.name == "DFXswiss/packages").config()
"""One without a `staging`: `develop` -> `main`."""


RELEASES, PLATFORM = "github-actions[bot]", "dfx-agent[bot]"
"""The release automation's account, and the App as which the platform opens the pull requests of its sessions."""


def opened(
    head: str, base: str, *, login: str | None = RELEASES, kind: str = "Bot", source: str = "DFXswiss/agent"
) -> dict[str, Any]:
    """GitHub's answer of a pull request from `head` of `source` into `base` by the account `login` of `kind`."""
    return {
        "user": {"login": login, "type": kind},
        "head": {"ref": head, "repo": {"full_name": source}},
        "base": {"ref": base, "repo": {"full_name": "DFXswiss/agent"}},
    }


@pytest.mark.parametrize(
    ("config", "pull", "expected"),
    [
        (CONFIG, opened("develop", "staging"), True),
        (CONFIG, opened("staging", "main"), True),
        (DIRECT, opened("develop", "main"), True),
        # past the `staging` the repository has, and from another branch
        (CONFIG, opened("develop", "main"), False),
        (CONFIG, opened("feature/x", "main"), False),
        (DIRECT, opened("staging", "main"), False),
        # opened by hand, from a fork, and under a configuration nobody read
        (CONFIG, opened("develop", "staging", login="dev-one", kind="User"), False),
        (CONFIG, opened("develop", "staging", source="dev-one/agent"), False),
        (None, opened("develop", "staging"), False),
        ({}, opened("develop", "staging"), False),
        # another bot, an account that only has the name, and an answer without the author
        (CONFIG, opened("develop", "staging", login="release-bot[bot]"), False),
        (CONFIG, opened("develop", "staging", kind="User"), False),
        (CONFIG, opened("develop", "staging", login=None), False),
        (CONFIG, opened("develop", "staging") | {"user": None}, False),
    ],
)
def test_only_the_release_automation_on_the_release_path_is_exempt(
    config: dict[str, Any] | None, pull: dict[str, Any], expected: bool
) -> None:
    """Red on the old state: a pull request a person opened on such a pair skipped both conditions."""
    assert rulesrelease.release_automation(pull, "DFXswiss/agent", config, "develop") is expected


@pytest.mark.parametrize(
    ("config", "head", "base"),
    [(CONFIG, "develop", "staging"), (CONFIG, "staging", "main"), (DIRECT, "develop", "main")],
)
def test_a_session_of_the_platform_on_a_release_pair_is_not_exempt(
    config: dict[str, Any], head: str, base: str
) -> None:
    """The platform's App opens the pull requests of the sessions and is a bot as well. Red while any bot counted as the
    release automation: such a pull request skipped both conditions."""
    pull = opened(head, base, login=PLATFORM)
    assert rulesrelease.release_automation(pull, "DFXswiss/agent", config, "develop") is False
    assert rulesrelease.release_automation(opened(head, base), "DFXswiss/agent", config, "develop") is True


def test_the_release_automation_is_the_account_the_release_source_check_demands() -> None:
    """One name in both places (ADR-758): another author of the release pull requests changes both together."""
    workflow = ROOT / ".github" / "workflows" / "platform-release-source.yml"
    assert f"AUTOMATION: '{rulesrelease.AUTHOR}'" in workflow.read_text("utf-8")


def test_facts_of_a_release_that_do_not_say_who_opened_it_decide_nothing() -> None:
    """A build of an earlier hub: it is built again at once, and until then nobody takes its silence for an answer."""
    assert hubfacts.proven({"head_release": False}) is True
    assert hubfacts.proven({"head_release": True}) is False
    for said in (True, False):
        assert hubfacts.proven({"head_release": True, rulesrelease.AUTOMATION: said}) is True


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
