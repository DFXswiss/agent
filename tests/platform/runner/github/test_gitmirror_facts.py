"""U-RUN-operations (ADR-4717): the repository a registration names for a ticket of the Git mirror, the hub's answer,
and the two fields of the results through the guest contract and the stored form."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, cast

import pytest

from agent_runner.github import gitmirror_facts
from agent_runner.operations import pipeline, register
from agent_runner.subagents import guest_features

GRANTED = {"url": "https://mirror.example:8443", "ticket": "cGF5bG9hZA.c2ln"}
REPO = {"repo": "Example-Org/One"}


@pytest.mark.parametrize(
    ("desired", "takes"),
    [
        ({"limits": {"api": 24, "git_mirror": True}}, True),
        ({"limits": {"api": 25, "git_mirror": True}}, True),
        ({"limits": {"api": 23, "git_mirror": True}}, False),
        ({"limits": {"api": True, "git_mirror": True}}, False),
        ({"limits": {"git_mirror": True}}, False),
        ({"limits": {"api": 24, "git_mirror": False}}, False),
        ({"limits": {"api": 24, "git_mirror": 1}}, False),
        ({"limits": {"api": 24}}, False),
        ({"limits": 24}, False),
        ({}, False),
        (None, False),
    ],
)
def test_a_repository_is_named_only_where_a_ticket_can_follow(desired: dict[str, Any] | None, takes: bool) -> None:
    assert gitmirror_facts.hub_takes(desired) is takes


def test_the_field_names_the_repository_of_a_read_of_whole_commits() -> None:
    for op_type in ("github.checkout", "github.bundle", "github.merge_base"):
        assert gitmirror_facts.field(op_type, {**REPO, "ref": "main"}, enabled=True) == {"git_mirror": REPO}
        assert gitmirror_facts.field(op_type, REPO, enabled=False) == {}
    assert gitmirror_facts.field("github.commit", REPO, enabled=True) == {}
    assert gitmirror_facts.field("github.checkout", {}, enabled=True) == {}
    assert gitmirror_facts.field("github.checkout", {"repo": "one"}, enabled=True) == {}


def test_the_answer_is_an_origin_and_a_ticket_or_nothing() -> None:
    assert gitmirror_facts.parse(None) is None
    assert gitmirror_facts.parse(GRANTED) == GRANTED
    found = register.parse_decision({"state": "accepted", "git_mirror": GRANTED})
    assert found.git_mirror == GRANTED
    assert register.parse_decision({"state": "accepted"}).git_mirror is None


@pytest.mark.parametrize(
    "value",
    [
        "https://mirror.example",
        {"url": GRANTED["url"]},
        {**GRANTED, "more": 1},
        {**GRANTED, "url": "https://mirror.example/path"},
        {**GRANTED, "url": "ftp://mirror.example"},
        {**GRANTED, "url": "https://user@mirror.example"},
        {**GRANTED, "url": None},
        {**GRANTED, "ticket": "one"},
        {**GRANTED, "ticket": "a." + "b" * 2047},
        {**GRANTED, "ticket": 1},
    ],
)
def test_an_answer_of_another_form_is_no_decision(value: object) -> None:
    with pytest.raises(ValueError, match="decision"):
        register.parse_decision({"state": "accepted", "git_mirror": value})
    assert gitmirror_facts.kept({"git_mirror": value}) is None


def test_the_ticket_is_kept_with_the_checks_of_its_operation() -> None:
    decision = register.Decision("accepted", git_mirror=GRANTED)
    checkout, comment = (SimpleNamespace(type=name) for name in ("github.checkout", "github.comment"))
    kept = pipeline._answered(cast(Any, checkout), decision)
    assert kept == {"git_mirror": GRANTED}
    assert gitmirror_facts.kept(kept) == GRANTED
    assert pipeline._answered(cast(Any, comment), decision) == {}
    assert pipeline._answered(cast(Any, checkout), register.Decision("accepted")) == {}
    assert gitmirror_facts.kept(None) is None


def test_the_ticket_for_the_sessions_own_git_data_has_its_own_field() -> None:
    """ADR-5951: the same form under another name, for the types that make or push commits too, from API 26."""
    for api, keeps in ((26, True), (27, True), (25, False)):
        assert gitmirror_facts.hub_keeps({"limits": {"api": api, "git_mirror": True}}) is keeps
    assert gitmirror_facts.hub_keeps({"limits": {"api": 26, "git_mirror": False}}) is False
    for op_type in ("github.commit", "github.push", "github.checkout", "github.bundle", "github.merge_base"):
        assert gitmirror_facts.session_field(op_type, REPO, enabled=True) == {"git_session": REPO}
        assert gitmirror_facts.session_field(op_type, REPO, enabled=False) == {}
    assert gitmirror_facts.session_field("github.rebase", REPO, enabled=True) == {}
    assert gitmirror_facts.session_field("github.commit", {"repo": "one"}, enabled=True) == {}
    found = register.parse_decision({"state": "accepted", "git_session": GRANTED})
    assert (found.git_session, found.git_mirror) == (GRANTED, None)
    with pytest.raises(ValueError, match="decision"):
        register.parse_decision({"state": "accepted", "git_session": {"url": GRANTED["url"]}})
    commit, comment = (cast(Any, SimpleNamespace(type=name)) for name in ("github.commit", "github.comment"))
    kept = pipeline._answered(commit, found)
    assert kept == {"git_session": GRANTED}
    assert gitmirror_facts.kept(kept, gitmirror_facts.SESSION_DATA) == GRANTED
    assert gitmirror_facts.kept(kept) is None
    assert pipeline._answered(comment, found) == {}


def test_a_guest_before_the_session_mirror_gets_the_result_without_it() -> None:
    result = {"commit_sha": "a" * 40}
    answer = {"status": "ok", "result": {**result, "session_mirror": {"behind": 1, "reason": "busy"}}}
    assert guest_features.without_session_mirror(answer) == {"status": "ok", "result": result}
    for other in ({"status": "ok"}, {"result": result}):
        assert guest_features.without_session_mirror(other) == other
    assert (guest_features.SESSION_MIRROR, guest_features.without_session_mirror) in guest_features.older_forms()


def test_a_guest_before_the_fields_gets_the_result_without_them() -> None:
    result = {"repo": "example-org/one", "commit_sha": "a" * 40}
    answer = {"status": "ok", "result": {**result, "source": "github", "mirror_fallback": "miss"}}
    assert guest_features.without_mirror_source(answer) == {"status": "ok", "result": result}
    for other in ({"status": "ok"}, {"result": result}, {"result": {"repo": "x", "source": "elsewhere"}}):
        assert guest_features.without_mirror_source(other) == other
    assert (guest_features.MIRROR_SOURCE, guest_features.without_mirror_source) in guest_features.older_forms()
