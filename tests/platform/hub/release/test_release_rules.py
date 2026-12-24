"""U-HUB-release (ADR-1821 section 12, amendment of 2026-12-24): the checks GitHub itself requires on `main` are a fact
the hub reads in the background from the rulesets and from the classic branch protection, kept with its time, and an
answer that does not tell is no answer: without a fresh read no exception holds.

Red on the old state: nothing read them; the exception assumed that `main` requires no named check."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import pytest

from agent_hub.mergepolicy.inputs import RULE_PAGES
from agent_hub.pulls.github_app import GitHubAppError
from agent_hub.release import exception, facts, rules
from tests.platform.hub.contexts.support import Checkpoints
from tests.platform.hub.release.support import NUMBER, RED, overview_row, release_pull
from tests.platform.hub.release.test_release_exception import Release


def branch(*contexts: str, level: str = "everyone", protected: bool = True, enabled: bool = True) -> dict[str, Any]:
    """GitHub's answer of the branch with a classic protection that requires `contexts`."""
    checks = {
        "enforcement_level": level,
        "contexts": list(contexts),
        "checks": [{"context": name, "app_id": None} for name in contexts],
    }
    return {
        "name": "main",
        "protected": protected,
        "protection": {"enabled": enabled, "required_status_checks": checks},
    }


OPEN = branch(level="off", protected=False, enabled=False)


def ruleset(*contexts: str, approvals: object = 0) -> list[dict[str, Any]]:
    """GitHub's answer of the rules of the branch: a ruleset that requires `contexts` and `approvals` reviews."""
    listed = [{"context": name, "integration_id": 1} for name in contexts]
    return [
        {"type": "pull_request", "parameters": {"required_approving_review_count": approvals}},
        {"type": "required_status_checks", "parameters": {"required_status_checks": listed}},
    ]


class GitHub:
    """The hub's REST read (`automerge.hubfacts.AppRead`): both answers, a failure where one is an exception."""

    def __init__(self, listed: Any, found: Any) -> None:
        self.answers = {rules.RULES_PATH: listed, rules.BRANCH_PATH: found}
        self.asked: list[str] = []

    async def _answer(self, path: str) -> Any:
        self.asked.append(path)
        found = self.answers[path]
        if isinstance(found, Exception):
            raise found
        return found

    async def items(self, path: str, *, max_pages: int) -> Any:
        assert max_pages == RULE_PAGES  # every page, never the first alone
        return await self._answer(path)

    async def get(self, path: str) -> Any:
        return await self._answer(path)


@pytest.mark.parametrize(
    ("listed", "found", "required"),
    [
        ([], OPEN, ()),
        (ruleset("b", "a"), branch(level="off", enabled=False), ("a", "b")),
        ([], branch("c"), ("c",)),
        (ruleset("a"), branch("c", "a"), ("a", "c")),
        ([], branch("c", level="non_admins"), ("c",)),
        ([], branch("c", level="off"), ()),
    ],
    ids=["nothing", "a ruleset", "classic", "both", "classic, admins free", "classic without checks"],
)
def test_the_required_checks_come_from_rulesets_and_classic_protection(
    listed: Any, found: Any, required: tuple[str, ...]
) -> None:
    """`non_admins` requires them of the hub's App, which is no administrator."""
    assert asyncio.run(rules.read(GitHub(listed, found))) == (required, 0)


@pytest.mark.parametrize(
    "found",
    [
        None,
        {**OPEN, "name": "staging"},
        {**OPEN, "protected": None},
        {"name": "main", "protected": True},
        {**OPEN, "protection": {"enabled": True}},
        {**OPEN, "protection": {"required_status_checks": {"enforcement_level": "off", "contexts": []}}},
        branch(level="off", enabled=False),
        branch(level=""),
        {**OPEN, "protection": {"enabled": True, "required_status_checks": {"enforcement_level": "everyone"}}},
        {
            **OPEN,
            "protection": {
                "enabled": True,
                "required_status_checks": {"enforcement_level": "everyone", "contexts": [], "checks": [{}]},
            },
        },
    ],
    ids=[
        "no answer",
        "another branch",
        "no word on the protection",
        "a protection not shown",
        "no required checks shown",
        "not said whether it is on",
        "protected by nothing that is shown",
        "no level",
        "no contexts",
        "a check without a context",
    ],
)
def test_an_answer_that_does_not_tell_is_no_answer(found: Any) -> None:
    with pytest.raises(GitHubAppError) as raised:
        asyncio.run(rules.read(GitHub([], found)))
    assert raised.value.code == rules.INVALID


def test_rules_out_of_form_are_no_answer() -> None:
    with pytest.raises(GitHubAppError) as raised:
        asyncio.run(rules.read(GitHub([{"type": "required_status_checks"}], OPEN)))
    assert raised.value.code == rules.INVALID


def test_the_most_approving_reviews_a_ruleset_asks_for_count() -> None:
    listed = [*ruleset(approvals=1), *ruleset(approvals=2), {"type": "deletion"}]
    assert asyncio.run(rules.read(GitHub(listed, OPEN))) == ((), 2)


@pytest.mark.parametrize(
    "rule",
    [*ruleset(approvals=None)[:1], *ruleset(approvals=-1)[:1], *ruleset(approvals=True)[:1], {"type": "pull_request"}],
    ids=["no number", "a negative number", "no integer", "no parameters"],
)
def test_a_review_rule_that_does_not_name_its_number_is_no_answer(rule: dict[str, Any]) -> None:
    with pytest.raises(GitHubAppError) as raised:
        asyncio.run(rules.read(GitHub([rule], OPEN)))
    assert raised.value.code == rules.INVALID


def once(checkpoints: Checkpoints, github: GitHub, guard: str = "ok") -> int:
    hub, org = checkpoints.outbox.hub, UUID(str(checkpoints.outbox.desk.org))
    state = SimpleNamespace(state=lambda _now: guard)
    return rules.run_pass(hub.pool, hub.clock, state, github, [(org, NUMBER)], run=asyncio.run)


def kept(checkpoints: Checkpoints) -> rules.Rules | None:
    hub, org = checkpoints.outbox.hub, UUID(str(checkpoints.outbox.desk.org))
    with hub.pool.connection() as connection:
        return rules.kept(connection, org, NUMBER, hub.clock())


def test_a_pass_keeps_the_names_until_they_are_too_old(checkpoints: Checkpoints) -> None:
    release_pull(checkpoints)
    hub = checkpoints.outbox.hub
    assert kept(checkpoints) is None
    read_at = hub.clock()
    assert once(checkpoints, GitHub(ruleset("a", approvals=1), branch("b"))) == 1
    assert kept(checkpoints) == rules.Rules(("a", "b"), 1, read_at)
    hub.clock.advance(facts.MAX_AGE.total_seconds())
    assert kept(checkpoints) is not None
    hub.clock.advance(1)
    assert kept(checkpoints) is None


def test_a_failed_read_keeps_its_code_and_lets_the_names_age_out(checkpoints: Checkpoints) -> None:
    overview_row(checkpoints, required=("a",))
    assert once(checkpoints, GitHub([], GitHubAppError("forbidden", 403))) == 0
    rows = "SELECT required, rules_error FROM hub.release_overview WHERE number = %s"
    assert checkpoints.outbox.desk.rows(rows, NUMBER) == [(["a"], "forbidden")]
    checkpoints.outbox.hub.clock.advance(facts.MAX_AGE.total_seconds() + 1)
    assert kept(checkpoints) is None
    assert once(checkpoints, GitHub([], OPEN)) == 1
    assert checkpoints.outbox.desk.rows(rows, NUMBER) == [([], None)]


def test_nothing_is_asked_with_a_low_budget_or_without_a_release(checkpoints: Checkpoints) -> None:
    github, hub = GitHub([], OPEN), checkpoints.outbox.hub
    assert once(checkpoints, github, guard="slow") == 0
    free = SimpleNamespace(state=lambda _now: "ok")
    assert rules.run_pass(hub.pool, hub.clock, free, github, [], run=asyncio.run) == 0
    assert github.asked == []


@pytest.mark.parametrize(
    "answers", [(ruleset("unit"), OPEN), ([], branch("unit"))], ids=["a ruleset", "classic protection"]
)
def test_what_github_requires_takes_no_exception(checkpoints: Checkpoints, answers: tuple[Any, Any]) -> None:
    """From GitHub's answer to the refusal, in both forms GitHub requires a check."""
    release = Release(checkpoints)
    assert once(checkpoints, GitHub(*answers)) == 1
    status, body = release.give(exception=list(RED))
    assert (status, body["detail"]) == (409, {"reason": exception.REQUIRED, "checks": [RED[0]]})
    assert once(checkpoints, GitHub([], OPEN)) == 1
    assert release.give(exception=list(RED))[0] == 200


def test_an_unreadable_protection_takes_no_exception_once_the_last_read_is_old(checkpoints: Checkpoints) -> None:
    release = Release(checkpoints)
    checkpoints.outbox.desk.execute(
        "UPDATE hub.release_overview SET required = NULL, approvals_required = NULL, rules_read_at = NULL"
    )
    assert once(checkpoints, GitHub([], {"name": "main", "protected": True})) == 0
    assert release.reason(release.give(exception=list(RED))) == exception.RULES_UNREAD
