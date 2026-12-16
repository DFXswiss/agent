"""The declared classes of auto-merge, checked by the hub (`agent_hub.automerge.declared`, ADR-1276 correction of
2026-12-16): the declaration in the text, the paths, the test of a bug fix and the switches of a feature behind a
switch - GitHub as an in-memory read."""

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


def pull(body: object) -> dict[str, Any]:
    return {"body": body, "base": {"sha": BASE}}


def check(
    read: Read, body: object, changed: list[Changed] | None, migration_files: object = False
) -> tuple[str, str | None]:
    return asyncio.run(
        declared.check(read, REPO, pull(body), HEAD, changed=changed, classes=CLASSES, migration_files=migration_files)
    )


BUGFIX = "EN:\nFix.\n<details>\n\nAuto-merge class: bugfix\n</details>"
FEATURE = "<details>\n- Auto-merge class: `feature_off`\n- Feature flag: `new_view`\n</details>"
FIX = [Changed("src/agent_hub/a.py", patch="@@ -1 +1 @@\n-x\n+y"), Changed("tests/platform/hub/test_a.py")]
CODE = [
    Changed("src/agent_hub/view.py", patch="+if features.on('new_view'):"),
    Changed("tests/platform/hub/test_view.py", patch="+new_view"),
]


# ---------------------------------------------------------------------------------------------- the declaration


@pytest.mark.parametrize(
    ("body", "found"),
    [
        (None, None),
        ("", None),
        ("no class at all", None),
        ("Auto-merge class: bugfix", declared.Declaration("bugfix")),
        ("  * Auto-merge class:   `bugfix`  ", declared.Declaration("bugfix")),
        ("+ Auto-merge class: feature_off\nFeature flag: a\nFeature flag: b_2", declared.Declaration("feature_off",
                                                                                                    ("a", "b_2"))),
        ("Feature flag: a", "class_declaration"),  # a switch without a class
        ("Auto-merge class: tests", "class_declaration"),  # the paths decide tests, never a declaration
        ("Auto-merge class: bugfix\nAuto-merge class: bugfix", "class_declaration"),
        ("Auto-merge class: bugfix\nFeature flag: a", "class_declaration"),
        ("Auto-merge class: feature_off", "class_declaration"),
        ("Auto-merge class: feature_off\nFeature flag: a\nFeature flag: a", "class_declaration"),
        ("Auto-merge class: feature_off\nFeature flag: New-View", "class_declaration"),
        ("Auto-merge class: feature_off\n" + "\n".join(f"Feature flag: s{n}" for n in range(21)), "class_declaration"),
        ("Auto-merge class: `", "class_declaration"),
        ("text Auto-merge class: bugfix", None),  # not a line of its own
    ],
)  # fmt: skip
def test_the_declaration(body: object, found: object) -> None:
    assert declared.declaration(body) == found


def test_the_changed_files_of_githubs_list() -> None:
    assert declared.changed_of(
        [
            {"filename": "a.py", "patch": "+x"},
            {"filename": "b.py", "previous_filename": "c.py", "patch": None},
            {"filename": None},
        ]
    ) == [Changed("a.py", None, "+x"), Changed("b.py", "c.py", None)]


# ---------------------------------------------------------------------------------------------- no class, bug fix


def test_a_text_without_declaration_is_no_class_and_reads_nothing() -> None:
    read = Read()
    assert check(read, "EN:\nA change.", FIX) == ("none", None)
    assert read.asked == []


def test_a_declaration_out_of_form_names_it() -> None:
    assert check(Read(), "Auto-merge class: hotfix", FIX) == ("none", "class_declaration")


def test_a_bug_fix_with_its_test_is_a_bug_fix() -> None:
    read = Read()
    assert check(read, BUGFIX, FIX) == ("bugfix", None)
    assert read.asked == []  # a bug fix reads no switch file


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
    found = asyncio.run(
        declared.check(Read(), REPO, pull(BUGFIX), HEAD, changed=FIX, classes={}, migration_files=False)
    )
    assert found == ("none", "bugfix_without_test")


@pytest.mark.parametrize("migration_files", [True, None])
def test_a_migration_or_an_unread_migration_fact_is_no_declared_class(migration_files: object) -> None:
    assert check(Read(), BUGFIX, FIX, migration_files) == ("none", "class_paths")


def test_a_cut_file_list_is_no_declared_class() -> None:
    assert check(Read(), BUGFIX, None) == ("none", "class_paths")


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
    changed = [*CODE, Changed(declared.FEATURES_PATH, patch='+    "new_view": {')]
    assert check(read, FEATURE, changed) == ("feature_off", None)
    assert read.asked == [HEAD, MERGE_BASE]


@pytest.mark.parametrize(
    ("head", "base", "reason"),
    [
        # the pull request switches production on for its own switch
        (features(new_view=(False, True)), features(new_view=(False, False)), "switch_on"),
        # it switches staging of another switch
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
    changed = [*CODE, Changed(declared.FEATURES_PATH)]
    assert check(read, FEATURE, changed) == ("none", reason)


@pytest.mark.parametrize(
    ("head", "changed", "reason"),
    [
        (features(new_view=(False, True)), CODE, "switch_on"),  # unchanged file, but the switch is on in production
        (features(new_view=(True, False)), CODE, "switch_on"),  # on in staging
        (features(other=(False, False)), CODE, "switch_unread"),  # the switch does not exist
        (None, CODE, "switch_unread"),  # no switch file
        ("[]", CODE, "switch_unread"),
        (json.dumps({"schema": "features/v2", "features": {}}), CODE, "switch_unread"),
        (json.dumps({"schema": "features/v1", "features": {"new_view": {"on": True}}}), CODE, "switch_unread"),
        (json.dumps({"schema": "features/v1", "features": []}), CODE, "switch_unread"),
        # no changed code file names the switch: only a test, a document, a file without patch, a near name
        (features(new_view=(False, False)), [Changed("tests/a/test_v.py", patch="new_view"),
                                             Changed("docs/v.md", patch="new_view"),
                                             Changed("src/v.py", patch=None),
                                             Changed("src/w.py", patch="+new_view_2 = 1")], "switch_unread"),
        (features(new_view=(False, False)), [Changed(declared.FEATURES_PATH, patch="new_view")], "switch_unread"),
    ],
)  # fmt: skip
def test_a_switched_feature_that_does_not_hold(head: str | None, changed: list[Changed], reason: str) -> None:
    base = features(new_view=(False, False))
    read = Read({HEAD: head, MERGE_BASE: base})
    assert check(read, FEATURE, changed) == ("none", reason)


def test_a_switched_feature_without_a_tests_class_counts_every_code_file() -> None:
    read = Read({HEAD: features(new_view=(False, False))})
    changed = [Changed("tests/a/test_v.py", patch="+new_view")]
    found = asyncio.run(
        declared.check(read, REPO, pull(FEATURE), HEAD, changed=changed, classes={}, migration_files=False)
    )
    assert found == ("feature_off", None)


@pytest.mark.parametrize(
    ("compare", "base"),
    [
        (GitHubAppError("unavailable", 502), {"sha": BASE}),
        ({"merge_base_commit": None}, {"sha": BASE}),
        ([], {"sha": BASE}),
        ({"merge_base_commit": {"sha": ""}}, {"sha": BASE}),
        (None, {}),  # the pull request names no base commit
        (None, "x"),
    ],
)
def test_a_merge_base_that_does_not_read_fails_closed(compare: Any, base: Any) -> None:
    read = Read({HEAD: features(new_view=(False, False)), MERGE_BASE: features(new_view=(False, False))}, compare)
    changed = [*CODE, Changed(declared.FEATURES_PATH)]
    found = asyncio.run(
        declared.check(
            read, REPO, {"body": FEATURE, "base": base}, HEAD, changed=changed, classes=CLASSES, migration_files=False
        )
    )
    assert found == ("none", "switch_unread")


def test_a_switch_file_that_does_not_read_fails_closed() -> None:
    read = Read({HEAD: GitHubAppError("unavailable", 502)})
    assert check(read, FEATURE, CODE) == ("none", "switch_unread")


@pytest.mark.parametrize("where", ["file", "compare"])
def test_the_budget_is_raised(where: str) -> None:
    """A failure of the budget (`rules.read.HOLDING`) is never a failing value: the build of the facts stops."""
    holding = GitHubAppError("rate_limited", 403)
    if where == "file":
        read = Read({HEAD: holding})
        changed = CODE
    else:
        read = Read({HEAD: features(new_view=(False, False))}, holding)
        changed = [*CODE, Changed(declared.FEATURES_PATH)]
    with pytest.raises(GitHubAppError, match="rate_limited"):
        check(read, FEATURE, changed)


def test_a_feature_may_not_touch_ci_or_dependencies() -> None:
    read = Read({HEAD: features(new_view=(False, False))})
    assert check(read, FEATURE, [*CODE, Changed("pyproject.toml")]) == ("none", "class_paths")
    assert read.asked == []


def test_the_reasons_are_the_conditions_class_reasons() -> None:
    from agent_hub.automerge.conditions import CLASS_REASONS, CLASSES  # noqa: PLC0415

    assert CLASS_REASONS[3:] == declared.REASONS
    assert set(declared.DECLARED) <= set(CLASSES)
