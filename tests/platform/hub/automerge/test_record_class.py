"""U-HUB-automerge (docs/platform/pull-request-records.md, "What follows a record instead of a comment"; ADR-1276): the
auto-merge class confirmed by the counted review records of the head while the switch `records_decide` is on, decided
without a database - the facts build's class (`hubfacts.head_class`), the confirmations of the review columns
(`review_columns.confirmations`, `confirmed_class`) and the decisions that take them (`review_columns.reviews_of`,
`hubfacts.facts_of`). The review columns themselves on PostgreSQL are
`tests/platform/hub/automerge/test_visual_carry.py`. The file is listed in `tests/platform/light-consistency.json`."""

from __future__ import annotations

import asyncio
import dataclasses
import json
from typing import Any
from uuid import UUID

import pytest

from agent_hub.automerge import hubfacts, review_columns
from agent_hub.automerge.conditions import Conditions
from agent_hub.automerge.rules import paths
from agent_hub.crypto.encoding import format_time
from tests.platform.hub.mergepolicy.corpus import NOW, REPOS, feature_facts

REPO = "dfxswiss/agent"
HEAD = "a" * 40
BUGFIX = "Auto-merge class: bugfix"
CONFIRMED = "Auto-merge class confirmed: bugfix"
CLASSES = json.dumps({"schema": paths.CLASSES_SCHEMA, "classes": {"tests": {"paths": ["tests/**"]}}})
"""The trusted `.github/auto-merge.json` of the default branch: the class `tests` takes every path below `tests/`."""
FIXED = [{"filename": "src/agent_hub/example.py"}, {"filename": "tests/platform/test_example.py"}]
"""A fix with its test: the paths a declared `bugfix` passes on (`declared.bugfix_reason`)."""
UNTESTED = [{"filename": "src/agent_hub/example.py"}]
TESTS_ONLY = [{"filename": "tests/platform/test_example.py"}]
UNCONFIRMED = {"change_class": "none", "class_check": "class_unconfirmed"}
OWED = {**UNCONFIRMED, review_columns.CLASS_OWED: "bugfix"}
"""The class facts a build of the switch keeps for a declared `bugfix` whose mechanical checks hold."""


def columns(first: str | None, second: str | None, *, held: tuple[bool, bool] = (True, True)) -> tuple[Any, ...]:
    """The review columns of two clean runs (`review_columns.COLUMNS`) whose records confirm `first` and `second`;
    `held` the `on_head` of each run (False: a record of another head)."""
    return ("no_defect", held[0], "no_defect", held[1], first, second)


@pytest.mark.parametrize(
    ("given", "owed", "expected"),
    [
        (columns("bugfix", "bugfix"), "bugfix", "bugfix"),
        (columns("feature_off", "feature_off"), "feature_off", "feature_off"),
        (columns("bugfix", "feature_off"), "bugfix", None),  # the two runs differ
        (columns("bugfix", None), "bugfix", None),  # Review 2's record confirms none
        (columns(None, "bugfix"), "bugfix", None),  # Review 1's record confirms none
        (columns("bugfix", "bugfix"), "feature_off", None),  # both confirm another class than the text declares
        (columns("bugfix", "bugfix", held=(True, False)), "bugfix", None),  # Review 2 of another head
        (columns("bugfix", "bugfix", held=(False, True)), "bugfix", None),  # Review 1 of another head
        (columns("refactor", "refactor"), "refactor", None),  # no class of the closed list
        (columns("bugfix", "bugfix"), None, None),  # the build owes none (switch off, or no declared class)
        (("no_defect", True, "no_defect", True), "bugfix", None),  # columns without the classes
    ],
)
def test_a_class_holds_only_when_both_counted_records_of_the_head_confirm_it(
    given: tuple[Any, ...], owed: str | None, expected: str | None
) -> None:
    assert review_columns.confirmed_class(owed, given) == expected
    assert review_columns.confirmed_class(owed, None) is None


def test_the_confirmations_are_the_classes_of_the_runs_that_count() -> None:
    assert review_columns.confirmations(columns("bugfix", "feature_off")) == ("bugfix", "feature_off")
    assert review_columns.confirmations(columns("bugfix", "tests", held=(False, True))) == (None, "tests")
    assert review_columns.confirmations(columns(None, None)) == (None, None)
    assert review_columns.confirmations(("no_defect", True, "no_defect", True)) == (None, None)
    # the reviews themselves are the first four values, as before the classes
    assert review_columns.words(columns("bugfix", None, held=(True, False))) == ("clean", "missing")


OWING = feature_facts(REPOS[0], review1="missing", review2="missing", **OWED)
"""The facts a build of the switch keeps for a declared `bugfix` whose mechanical checks hold, before the records."""


@pytest.mark.parametrize(
    "given",
    [columns("bugfix", None), columns("bugfix", "feature_off"), columns("bugfix", "bugfix", held=(True, False))],
)
def test_the_decision_takes_the_class_from_the_same_records_as_the_reviews(given: tuple[Any, ...]) -> None:
    found = review_columns.reviews_of(OWING, columns("bugfix", "bugfix"))
    assert (found.review1, found.review2, found.change_class, found.class_check) == ("clean", "clean", "bugfix", None)
    unconfirmed = review_columns.reviews_of(OWING, given)
    assert (unconfirmed.change_class, unconfirmed.class_check) == ("none", "class_unconfirmed")
    # a build without the switch owes nothing: the records change no class it decided from the comments
    built = dataclasses.replace(OWING, class_owed=None)
    assert review_columns.reviews_of(built, columns("bugfix", "bugfix")).change_class == "none"


def kept(reviews: tuple[Any, ...]) -> hubfacts.Kept:
    """The kept facts of `OWING` as the build keeps them (`hubfacts.keep`), with the review columns `reviews`."""
    data = {**dataclasses.asdict(OWING), "head_at": format_time(NOW), "merge_methods": ["squash"]}
    for name in ("head_key", "facts_key", "head_sha", "named_checks"):
        data.pop(name)
    return hubfacts.Kept(UUID(int=1), 7, HEAD, data, True, reviews=reviews)


@pytest.mark.parametrize("records", [False, True])
def test_the_link_s_decision_confirms_the_owed_class_only_with_the_switch(records: bool) -> None:
    """`hubfacts.facts_of`: with the switch the class the build owes holds once the review columns confirm it, and the
    facts key follows it; without, the kept facts decide as built (`none`, `class_unconfirmed`)."""
    confirmed = hubfacts.facts_of(kept(columns("bugfix", "bugfix")), Conditions(), records=records)
    missing = hubfacts.facts_of(kept(columns("bugfix", None)), Conditions(), records=records)
    expected = ("bugfix", None) if records else ("none", "class_unconfirmed")
    assert (confirmed.change_class, confirmed.class_check) == expected
    assert (missing.change_class, missing.class_check) == ("none", "class_unconfirmed")
    assert (confirmed.facts_key != missing.facts_key) is records


class Read:
    """The build's reads of the class: the trusted classes file, nothing else (a declared `bugfix` reads no switch)."""

    def __init__(self) -> None:
        self.paths: list[str] = []

    async def file(self, repo: str, path: str, ref: str) -> str | None:
        self.paths.append(path)
        return CLASSES if path == hubfacts.CLASSES_PATH else None

    async def get(self, path: str, params: Any = None) -> Any:
        raise AssertionError(path)


def classed(body: str, files: list[dict[str, Any]], bodies: tuple[str | None, str | None]) -> dict[str, Any]:
    """`hubfacts.head_class` of a pull request with the text `body`, the changed `files` and the review comments
    `bodies`; it reads the trusted classes file and nothing else."""
    pull = {"body": body, "base": {"sha": "b" * 40}}
    read = Read()
    found = asyncio.run(
        hubfacts.head_class(read, REPO, pull, HEAD, "develop", files=files, migration_files=False, bodies=bodies)
    )
    assert read.paths == [hubfacts.CLASSES_PATH]
    return found


@pytest.mark.parametrize("records", [False, True])
def test_the_build_owes_the_class_to_the_records_only_with_the_switch(
    monkeypatch: pytest.MonkeyPatch, records: bool
) -> None:
    """Off, the build's class is the one from before the switch: confirmed by the counted comments, else
    `class_unconfirmed`. On, no comment confirms anything: a declared class whose mechanical checks hold is kept as
    `none` with `class_unconfirmed` and the class it owes."""
    monkeypatch.setattr(review_columns, "_BOUND", [records])
    commented = {"change_class": "bugfix", "class_check": None}
    assert classed(BUGFIX, FIXED, (CONFIRMED, CONFIRMED)) == (OWED if records else commented)
    assert classed(BUGFIX, FIXED, (None, None)) == (OWED if records else UNCONFIRMED)
    # a class that does not hold on its paths owes nothing, in both states
    untested = {"change_class": "none", "class_check": "bugfix_without_test"}
    assert classed(BUGFIX, UNTESTED, (CONFIRMED, CONFIRMED)) == untested
    # no declared class, or a class the paths decide, owes nothing either
    assert classed("No class.", FIXED, (CONFIRMED, CONFIRMED)) == {"change_class": "none", "class_check": None}
    assert classed(BUGFIX, TESTS_ONLY, (None, None)) == {"change_class": "tests", "class_check": None}
