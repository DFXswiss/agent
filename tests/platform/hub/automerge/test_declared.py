"""The declared classes of auto-merge, checked by the hub on mechanical facts only (`agent_hub.automerge.declared`,
ADR-1276 correction of 2026-12-16): the declaration in the text, the confirmation by both reviews of the head, the
paths and the switches - GitHub as an in-memory read. The hub judges no kind of change."""

from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest

from agent_hub.automerge import declared
from agent_hub.automerge.declared import Changed
from agent_hub.automerge.rules.paths import ChangeClass
from agent_hub.pulls.github_app import GitHubAppError

REPO = "o/r"
HEAD = "a" * 40
BASE = "b" * 40
MERGE_BASE = "c" * 40
CLASSES = {"tests": ChangeClass(("tests/**",), ("tests/platform/*.py",))}


def features(**switches: tuple[bool, bool]) -> str:
    """A `features/v1` file: each switch with its `stg` and `prd` values (`dev` and `local` on)."""
    return json.dumps(
        {
            "schema": "features/v1",
            "features": {
                name: {"environments": {"dev": True, "stg": stg, "prd": prd, "local": True}}
                for name, (stg, prd) in switches.items()
            },
        }
    )


class Read:
    """GitHub as `declared` reads it: the switch file by ref, and the comparison of the base with the head."""

    def __init__(self, files: dict[str, Any] | None = None, compare: Any = None) -> None:
        self.files = files or {}
        self.compare = {"merge_base_commit": {"sha": MERGE_BASE}} if compare is None else compare
        self.asked: list[str] = []

    async def file(self, repo: str, path: str, ref: str) -> Any:
        assert (repo, path) == (REPO, declared.FEATURES_PATH)
        self.asked.append(ref)
        found = self.files.get(ref)
        if isinstance(found, Exception):
            raise found
        return found

    async def get(self, path: str, params: Any = None) -> Any:
        assert path == f"/repos/{REPO}/compare/{BASE}...{HEAD}"
        if isinstance(self.compare, Exception):
            raise self.compare
        return self.compare


def check(
    read: Read,
    body: object,
    changed: list[Changed] | None,
    *,
    migration_files: object = False,
    confirmed: tuple[str | None, str | None] | None = None,
    base: Any = None,
    classes: Any = None,
) -> tuple[str, str | None]:
    """The check of a head whose reviews confirm the declared class (`confirmed` None: the class of the text)."""
    found = declared.declaration(body)
    name = found.name if isinstance(found, declared.Declaration) else None
    return asyncio.run(
        declared.check(
            read,
            REPO,
            {"body": body, "base": {"sha": BASE} if base is None else base},
            HEAD,
            changed=changed,
            classes=CLASSES if classes is None else classes,
            migration_files=migration_files,
            confirmed=(name, name) if confirmed is None else confirmed,
        )
    )


BUGFIX = "EN:\nFix.\n<details>\n\nAuto-merge class: bugfix\n</details>"
FEATURE = "<details>\n- Auto-merge class: `feature_off`\n- Feature flag: `new_view`\n</details>"
FIX = [Changed("src/agent_hub/a.py"), Changed("tests/platform/hub/test_a.py")]
CODE = [Changed("src/agent_hub/view.py"), Changed("tests/platform/hub/test_view.py")]


# ---------------------------------------------------------------------------------------------- the declaration


@pytest.mark.parametrize(
    ("body", "found"),
    [
        (None, None),
        ("", None),
        ("no class at all", None),
        ("Auto-merge class: bugfix", declared.Declaration("bugfix")),
        ("  * Auto-merge class:   `bugfix`  ", declared.Declaration("bugfix")),
        ("Auto-merge class: tests", declared.Declaration("tests")),
        ("Auto-merge class: bugfix\nAuto-merge class: bugfix", declared.Declaration("bugfix")),  # counted once
        ("+ Auto-merge class: feature_off\nFeature flag: a\nFeature flag: b_2\nFeature flag: a",
         declared.Declaration("feature_off", ("a", "b_2"))),
        ("Feature flag: a", "class_declaration"),  # a switch without a class
        ("Auto-merge class: hotfix", "class_declaration"),
        ("Auto-merge class: bugfix\nAuto-merge class: tests", "class_declaration"),
        ("Auto-merge class: bugfix\nFeature flag: a", "class_declaration"),
        ("Auto-merge class: tests\nFeature flag: a", "class_declaration"),
        ("Auto-merge class: feature_off", "class_declaration"),
        ("Auto-merge class: feature_off\nFeature flag: New-View", "class_declaration"),
        ("Auto-merge class: feature_off\n" + "\n".join(f"Feature flag: s{n}" for n in range(21)), "class_declaration"),
        ("Auto-merge class: `", "class_declaration"),
        ("text Auto-merge class: bugfix", None),  # not a line of its own
    ],
)  # fmt: skip
def test_the_declaration(body: object, found: object) -> None:
    assert declared.declaration(body) == found


@pytest.mark.parametrize(
    ("body", "found"),
    [
        ("<details>\nAuto-merge class confirmed: bugfix\n</details>", "bugfix"),
        ("- Auto-merge class confirmed: `feature_off`", "feature_off"),
        ("Auto-merge class confirmed: bugfix\nAuto-merge class confirmed: bugfix", None),  # one line, not two
        ("Auto-merge class: bugfix", None),  # a declaration is no confirmation
        ("", None),
        (None, None),
    ],
)
def test_the_confirmation_of_a_review(body: object, found: str | None) -> None:
    assert declared.confirmation(body) == found


def test_the_changed_files_of_githubs_list() -> None:
    assert declared.changed_of(
        [{"filename": "a.py", "patch": "+x"}, {"filename": "b.py", "previous_filename": "c.py"}, {"filename": None}]
    ) == [Changed("a.py"), Changed("b.py", "c.py")]


# ---------------------------------------------------------------------------------------------- no class, bug fix


def test_a_text_without_declaration_is_no_class_and_reads_nothing() -> None:
    read = Read()
    assert check(read, "EN:\nA change.", FIX) == ("none", None)
    assert read.asked == []


def test_a_declaration_out_of_form_names_it() -> None:
    assert check(Read(), "Auto-merge class: hotfix", FIX) == ("none", "class_declaration")


def test_a_bug_fix_both_reviews_confirm_is_a_bug_fix() -> None:
    read = Read()
    assert check(read, BUGFIX, FIX) == ("bugfix", None)
    assert read.asked == []  # a bug fix reads no switch file


@pytest.mark.parametrize(
    "confirmed",
    [(None, None), ("bugfix", None), (None, "bugfix"), ("bugfix", "feature_off"), ("tests", "tests")],
)
def test_a_class_the_reviews_do_not_both_confirm_is_no_class(confirmed: tuple[str | None, str | None]) -> None:
    """The hub judges no kind of change: a declared class merges only when Review 1 and Review 2 of the head both
    confirm exactly it (a text changed after the reviews is never merged on)."""
    assert check(Read(), BUGFIX, FIX, confirmed=confirmed) == ("none", "class_unconfirmed")


@pytest.mark.parametrize(
    ("changed", "reason"),
    [
        ([Changed("src/agent_hub/a.py")], "bugfix_without_test"),
        ([Changed("tests/platform/hub/test_a.py")], "bugfix_without_test"),  # only a test: no fix
        ([Changed("src/a.py"), Changed("tests/platform/conftest_like.py")], "bugfix_without_test"),  # no test file
        ([*FIX, Changed("src/agent_hub/features.json")], "class_paths"),
        ([*FIX, Changed("contracts/api/objects.json")], "class_paths"),
        ([*FIX, Changed(".github/workflows/x.yml")], "class_paths"),
        ([*FIX, Changed("web/package-lock.json")], "class_paths"),
        ([Changed("src/b.py", previous="deploy/b.py"), Changed("tests/x/test_b.py")], "class_paths"),
        ([], "class_paths"),
    ],
)
def test_a_bug_fix_that_does_not_hold(changed: list[Changed], reason: str) -> None:
    assert check(Read(), BUGFIX, changed) == ("none", reason)


def test_a_bug_fix_without_a_tests_class_has_no_test() -> None:
    assert check(Read(), BUGFIX, FIX, classes={}) == ("none", "bugfix_without_test")


@pytest.mark.parametrize("migration_files", [True, None])
def test_a_migration_or_an_unread_migration_fact_is_no_declared_class(migration_files: object) -> None:
    assert check(Read(), BUGFIX, FIX, migration_files=migration_files) == ("none", "class_paths")


def test_a_cut_file_list_is_no_declared_class() -> None:
    assert check(Read(), BUGFIX, None) == ("none", "class_paths")


def test_declared_tests_on_paths_that_are_not_tests_are_no_class() -> None:
    """`tests` is decided by the paths (`rules.paths.change_class`); the declaration alone never makes it."""
    assert check(Read(), "Auto-merge class: tests", FIX) == ("none", "class_paths")


# ---------------------------------------------------------------------------------------------- a switched feature


def test_a_feature_behind_a_switch_that_stays_off() -> None:
    read = Read({HEAD: features(new_view=(False, False), other=(True, True))})
    assert check(read, FEATURE, CODE) == ("feature_off", None)
    assert read.asked == [HEAD]  # the switch file is unchanged: no merge base read


def test_a_new_switch_off_on_staging_and_production() -> None:
    read = Read(
        {
            HEAD: features(new_view=(False, False), other=(True, True)),
            MERGE_BASE: features(other=(True, True), gone=(False, False)),
        }
    )
    assert check(read, FEATURE, [*CODE, Changed(declared.FEATURES_PATH)]) == ("feature_off", None)
    assert read.asked == [HEAD, MERGE_BASE]


@pytest.mark.parametrize(
    ("head", "base", "reason"),
    [
        # the pull request switches production on for its own switch
        (features(new_view=(False, True)), features(new_view=(False, False)), "switch_on"),
        # it switches staging of another switch on
        (features(new_view=(False, False), other=(True, False)), features(new_view=(False, False),
                                                                          other=(False, False)), "switch_on"),
        # it switches production of another switch off
        (features(new_view=(False, False), other=(True, False)), features(new_view=(False, False),
                                                                          other=(True, True)), "switch_on"),
        # a new switch on for staging
        (features(new_view=(True, False)), features(), "switch_on"),
        # a removed switch that was on in production
        (features(new_view=(False, False)), features(new_view=(False, False), other=(False, True)), "switch_on"),
        # the file at the merge base does not read
        (features(new_view=(False, False)), None, "switch_unread"),
        (features(new_view=(False, False)), "{", "switch_unread"),
    ],
)  # fmt: skip
def test_a_switch_file_change_that_does_not_hold(head: str, base: str | None, reason: str) -> None:
    read = Read({HEAD: head, MERGE_BASE: base})
    assert check(read, FEATURE, [*CODE, Changed(declared.FEATURES_PATH)]) == ("none", reason)


@pytest.mark.parametrize(
    ("head", "reason"),
    [
        (features(new_view=(False, True)), "switch_on"),  # unchanged file, but the switch is on in production
        (features(new_view=(True, False)), "switch_on"),  # on in staging
        (features(other=(False, False)), "switch_unread"),  # the switch does not exist
        (None, "switch_unread"),  # no switch file
        ("[]", "switch_unread"),
        (json.dumps({"schema": "features/v2", "features": {}}), "switch_unread"),
        (json.dumps({"schema": "features/v1", "features": {"new_view": {"on": True}}}), "switch_unread"),
        (json.dumps({"schema": "features/v1", "features": []}), "switch_unread"),
    ],
)
def test_a_switched_feature_that_does_not_hold(head: str | None, reason: str) -> None:
    assert check(Read({HEAD: head}), FEATURE, CODE) == ("none", reason)


@pytest.mark.parametrize(
    ("compare", "base"),
    [
        (GitHubAppError("unavailable", 502), None),
        ({"merge_base_commit": None}, None),
        ([], None),
        ({"merge_base_commit": {"sha": ""}}, None),
        (None, {}),  # the pull request names no base commit
        (None, "x"),
    ],
)
def test_a_merge_base_that_does_not_read_fails_closed(compare: Any, base: Any) -> None:
    read = Read({HEAD: features(new_view=(False, False)), MERGE_BASE: features(new_view=(False, False))}, compare)
    changed = [*CODE, Changed(declared.FEATURES_PATH)]
    assert check(read, FEATURE, changed, base=base) == ("none", "switch_unread")


def test_a_switch_file_that_does_not_read_fails_closed() -> None:
    assert check(Read({HEAD: GitHubAppError("unavailable", 502)}), FEATURE, CODE) == ("none", "switch_unread")


@pytest.mark.parametrize("where", ["file", "compare"])
def test_the_budget_is_raised(where: str) -> None:
    """A failure of the budget (`rules.read.HOLDING`) is never a failing value: the build of the facts stops."""
    holding = GitHubAppError("rate_limited", 403)
    if where == "file":
        read, changed = Read({HEAD: holding}), CODE
    else:
        read, changed = (
            Read({HEAD: features(new_view=(False, False))}, holding),
            [*CODE, Changed(declared.FEATURES_PATH)],
        )
    with pytest.raises(GitHubAppError, match="rate_limited"):
        check(read, FEATURE, changed)


def test_a_feature_may_not_touch_ci_or_dependencies() -> None:
    read = Read({HEAD: features(new_view=(False, False))})
    assert check(read, FEATURE, [*CODE, Changed("pyproject.toml")]) == ("none", "class_paths")
    assert read.asked == []


def test_a_mechanical_failure_is_named_before_a_missing_confirmation() -> None:
    read = Read({HEAD: features(new_view=(False, True))})
    assert check(read, FEATURE, CODE, confirmed=(None, None)) == ("none", "switch_on")


def test_the_reasons_are_the_conditions_class_reasons() -> None:
    from agent_hub.automerge.conditions import CLASS_REASONS, CLASSES  # noqa: PLC0415

    assert CLASS_REASONS[3:] == declared.REASONS
    assert set(declared.DECLARED) <= set(CLASSES)
