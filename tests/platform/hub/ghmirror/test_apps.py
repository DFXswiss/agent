"""U-HUB-ghmirror (ADR-2032, amendment of 2026-12-30; `agent_hub.ghmirror.apps`): which App a check run is of as the
mirror judges it. The rule is the mirror's own: whatever it says, the readers of GitHub's lists keep theirs
(`agent_hub.dfx_app.display`, `agent_runner.github.merge`)."""

from __future__ import annotations

import itertools
from typing import Any

import pytest

from agent_hub.dfx_app import display
from agent_hub.ghmirror import apps

HUB = {"id": 6080269, "slug": "dfx-agent"}
ACTIONS = {"id": 15368, "slug": "github-actions"}
IDS: list[Any] = [None, 6080269, 15368, 777, 0, -1, True, 6080269.0, "6080269", 2**63]
SLUGS: list[Any] = [None, "dfx-agent", "github-actions", "other-ci", "", 5, "x" * 101]
SUITES: list[Any] = ["absent", None, {}, HUB, {"id": 6080269}, {"id": 777, "slug": "other-ci"}, {"id": 0}, ACTIONS]
READABLE = (6080269, 15368, 777, "dfx-agent", "github-actions", "other-ci")


@pytest.mark.parametrize(
    ("one", "other", "same"),
    [
        ((1, "a"), (1, "a"), True),
        ((1, "a"), (1, None), True),
        ((1, None), (1, None), True),
        ((1, "a"), (None, "a"), True),
        ((None, "a"), (None, "a"), True),
        ((1, "a"), (2, "b"), False),
        ((1, None), (2, "b"), False),
        ((None, "a"), (2, "b"), False),
        ((1, "a"), (1, "b"), None),
        ((1, "a"), (2, "a"), None),
        ((1, None), (None, "a"), None),
        ((1, "a"), (None, None), None),
        ((None, None), (None, None), None),
        ((1, "a"), (1, ""), None),
        ((1, "a"), (0, "a"), None),
        ((1, "a"), (0, None), False),
        ((1, None), (True, None), False),
        ((1, None), (1.0, None), False),
    ],
)
def test_two_apps_are_the_same_only_where_nothing_contradicts_it(
    one: tuple[Any, Any], other: tuple[Any, Any], same: bool | None
) -> None:
    assert apps.same_app(one, other) is apps.same_app(other, one) is same


def test_a_display_of_the_mirror_is_one_of_the_hub_whose_app_nothing_contradicts() -> None:
    for app_id, slug in itertools.product(IDS, SLUGS):
        by_app = (repr(app_id), slug) in (("6080269", "dfx-agent"), ("6080269", None), ("None", "dfx-agent"))
        for name in ("test", "agent/light-checks"):
            assert apps.shown(app_id, slug, name) is by_app, (app_id, slug, name)
            assert display.shown(app_id, slug, name) or not by_app  # never one the other readers take for a check
        assert not apps.shown(app_id, slug, "agent/approval")


def test_an_app_named_in_unreadable_or_contradicting_parts_is_contested() -> None:
    """Every part of the run's and of its suite's App right, missing, another App's or unreadable."""
    pairs = {("6080269", "'dfx-agent'"), ("15368", "'github-actions'"), ("777", "'other-ci'")}
    for app_id, slug, suite in itertools.product(IDS, SLUGS, SUITES):
        run = {"app": {"id": app_id, "slug": slug}, "check_suite": {} if suite == "absent" else {"app": suite}}
        named = [part for app in (run["app"], suite) if isinstance(app, dict) for part in app.values()]
        said = {repr(part) for part in named if part is not None}
        whole = said <= {repr(part) for part in READABLE} and any(said <= set(pair) for pair in pairs)
        assert apps.contested(run) is not whole, run
    no_objects: list[Any] = ["dfx-agent", [], 5]
    for broken in no_objects:  # where an object of the App or the suite stands
        assert apps.contested({"app": broken})
        assert apps.contested({"app": HUB, "check_suite": broken})
    assert not apps.contested({})
