"""The CI start rule in the CI controller (ADR-889, ADR-902, ADR-4552): a draft without the label `ci` starts nothing
before a clean Review 1 record of its head (where the review records decide), except the light checks a person's manual
command `/agent-ci run <head sha> <check> ...` names, for exactly that head; the label `ci` or a pull request that is no
draft queues the light checks, which start once the head's Review 1 comment exists; a heavy check never starts - not by
itself, not on a release head, not on a command, and one an older controller left ends; a newer head cancels the checks
of the older one at once."""

from __future__ import annotations

import asyncio
import json
from dataclasses import replace
from pathlib import Path
from typing import Any

import httpx
import pytest

from agent_runner.ci.area import TIME
from agent_runner.ci.controller import HELD, NO_HEAVY, PAUSED, TICK_S, UNKNOWN_CHECK, Controller, Orphan, light_allowed
from agent_runner.ci.definition import parse, version_of
from agent_runner.ci.github import COMMAND, AppGitHub, Commands, GitHubUnavailable, Order, Pull, order_of
from agent_runner.ci.link import LinkDown, LinkRefused

from .kit import FIXED, PR_OWNER, REPO, SHA, WG, config, config_data
from .test_controller import NEW, FakeLink, _controller, _statuses, _tick, tick_order  # noqa: F401 - fixture

MIXED = json.dumps(
    {
        "checks": [
            {"name": "lint", "kind": "light", "command": "make lint", "cpus": 4},
            {"name": "suite", "kind": "heavy", "command": "pytest", "cpus": 8},
            {"name": "e2e", "command": "npm run e2e", "cpus": 4},  # no kind: heavy
        ]
    }
).encode()
LIGHT = json.dumps({"checks": [{**check, "kind": "light"} for check in json.loads(MIXED)["checks"]]}).encode()
"""The checks of `MIXED`, each of them light: on a draft without the label `ci` only a command starts one."""
DRAFT = Pull(7, SHA, "develop", draft=True)
WALL = 1_000_000.0
"""The controller's wall clock in `_controller`: it started then."""


def _mixed(tmp_path: Path, **changes: Any) -> tuple[Controller, Any, Any, list[float], list[str], list[Order]]:
    control, link, github, clock, logs = _controller(tmp_path, **changes)
    github.files["develop"] = MIXED
    github.files["main"] = MIXED
    orders: list[Order] = []

    async def commands(repository: Any) -> Commands:
        return Commands(tuple(orders))

    control.commands = commands
    return control, link, github, clock, logs, orders


def _ordered(tmp_path: Path, **changes: Any) -> tuple[Controller, Any, Any, list[float], list[str], list[Order]]:
    """`_mixed` with the light checks of `LIGHT` alone and the pull request `DRAFT`: what starts there, a command
    ordered."""
    control, link, github, clock, logs, orders = _mixed(tmp_path, **changes)
    github.files["develop"] = LIGHT
    github.open = [DRAFT]
    return control, link, github, clock, logs, orders


def _started(link: Any) -> list[tuple[int, str, str]]:
    return [(body["head"]["number"], body["head"]["sha"], body["check"]["name"]) for body in link.ops("check")]


def test_a_check_without_kind_is_heavy_and_the_kinds_parse() -> None:
    kinds = {check.name: (check.kind, check.heavy) for check in parse(MIXED)}
    assert kinds == {"lint": ("light", False), "suite": ("heavy", True), "e2e": ("heavy", True)}


def test_light_allowed_reads_draft_and_the_label_without_case() -> None:
    assert light_allowed(Pull(7, SHA, "develop"))
    assert not light_allowed(Pull(7, SHA, "develop", draft=True))
    assert light_allowed(Pull(7, SHA, "develop", draft=True, labels=("ci",)))
    assert light_allowed(Pull(7, SHA, "develop", draft=True, labels=("CI",)))
    assert not light_allowed(Pull(7, SHA, "develop", draft=True, labels=("ci-heavy", "unblocks-develop")))


def test_a_draft_without_the_label_starts_nothing(tmp_path: Path) -> None:
    control, link, github, _clock, _logs, _orders = _mixed(tmp_path)
    github.open = [Pull(7, SHA, "develop", draft=True, labels=("bug",))]
    for _ in range(3):
        _tick(control)
    assert link.ops("pull") == []  # not even attributed
    assert link.ops("check") == []
    assert link.ops("capacity") == []
    assert github.archives == []
    assert github.statuses == []
    assert link.audits == []
    assert control.heads == {}


def test_a_clean_review_1_record_starts_the_light_checks_of_a_draft(tmp_path: Path) -> None:
    """Where the review records decide nobody sets the label `ci`, and the draft leaves draft only once these checks
    passed, so the record alone starts them - never a heavy one."""
    control, link, github, _clock, _logs, _orders = _mixed(tmp_path)
    link.records = True
    github.open = [Pull(7, SHA, "develop", draft=True)]
    link.first[SHA] = False
    _tick(control)
    link.unread = "timeout"
    _tick(control)
    link.unread = None
    link.fail["review"] = [LinkDown("x")]
    _tick(control)
    assert (link.ops("pull"), github.statuses, control.heads) == ([], [], {})  # no record: as before
    link.first[SHA] = True
    _tick(control)
    assert _started(link) == [(7, SHA, "lint")]
    assert {context for _sha, context, *_ in github.statuses} == {"agent/lint", "agent/ci"}
    # a runner that does not answer afterwards never stops the running check
    link.fail["review"] = [LinkDown("x")] * 3
    _tick(control)
    assert link.ops("cancel") == []
    link.finish("ck-000000000001")
    _tick(control, poll=False)
    assert _statuses(github, "agent/ci")[-1] == ("success", "1 of 1 passed")
    # a newer head needs its own record
    link.fail["review"] = []
    link.first[NEW] = False
    github.open = [Pull(7, NEW, "develop", draft=True)]
    _tick(control)
    assert _started(link) == [(7, SHA, "lint")]


@pytest.mark.parametrize("labels", [(), ("ci",)])
def test_a_record_older_than_the_label_and_the_controller_starts_the_light_checks(
    tmp_path: Path, labels: tuple[str, ...]
) -> None:
    """No order of events matters: every poll judges every open pull request anew, so a record that was there before the
    controller's first poll starts the light checks, and one older than the label does as well."""
    control, link, github, _clock, _logs, _orders = _mixed(tmp_path)
    link.records = True
    github.open = [Pull(7, SHA, "develop", draft=True, labels=labels)]
    github.fail["open_pulls"] = ["rate_limited"] * 2
    _tick(control)
    _tick(control)
    assert _started(link) == []  # GitHub's quota is used up: no list of the open pull requests
    _tick(control)
    assert _started(link) == [(7, SHA, "lint")]


@pytest.mark.parametrize("labels", [(), ("ci",)])
def test_a_record_or_the_label_starts_nothing_for_a_pull_request_no_session_created(
    tmp_path: Path, labels: tuple[str, ...]
) -> None:
    """DFXswiss/backend#6068 at b1da9ed7 (2026-12-26): a person opened it before the platform existed, so D-12 refuses
    its head, with a clean Review 1 record as well as with the label `ci`; the refusal is audited once."""
    control, link, github, _clock, logs, _orders = _mixed(tmp_path)
    link.records = True
    github.open = [Pull(9, SHA, "develop", draft=True, labels=labels)]
    _tick(control)
    _tick(control)
    assert (link.ops("check"), github.statuses, control.heads) == ([], [], {})
    assert [(audit["result"], audit["detail"]["reason"]) for audit in link.audits] == [
        ("denied", "pull_request_not_from_agent")
    ]
    assert logs.count("ci.head_refused number=9 reason=pull_request_not_from_agent") == 1


def test_a_check_the_record_queued_needs_the_label_once_the_comments_decide_again(tmp_path: Path) -> None:
    """The check waits for room when the records stop deciding: the Review 1 comment of the head counts then, and the
    comment rule asks a draft for the label `ci`, so nothing starts on the remembered record."""
    control, link, github, _clock, _logs, _orders = _mixed(tmp_path)
    link.records, link.fits[4] = True, False
    github.open = [Pull(7, SHA, "develop", draft=True)]
    _tick(control)
    assert _started(link) == []  # no room
    link.records, link.fits[4] = False, True
    _tick(control)
    assert (_started(link), _statuses(github, "agent/lint")[-1]) == ([], ("pending", PAUSED))
    github.open = [Pull(7, SHA, "develop", draft=True, labels=("ci",))]
    _tick(control)
    assert _started(link) == [(7, SHA, "lint")]


def test_a_draft_labelled_first_keeps_its_checks_once_its_record_counts(tmp_path: Path) -> None:
    control, link, github, _clock, _logs, _orders = _mixed(tmp_path)
    link.records = True
    github.open = [Pull(7, SHA, "develop", draft=True, labels=("ci",))]
    _tick(control)
    github.open = [Pull(7, SHA, "develop", draft=True)]
    _tick(control)
    assert _started(link) == [(7, SHA, "lint")]
    assert link.ops("cancel") == []


def test_the_label_ci_on_a_draft_starts_only_the_light_checks(tmp_path: Path) -> None:
    control, link, github, _clock, logs, _orders = _mixed(tmp_path)
    github.open = [Pull(7, SHA, "develop", draft=True)]
    _tick(control)
    assert link.ops("check") == []
    github.open = [Pull(7, SHA, "develop", draft=True, labels=("CI",))]
    _tick(control)
    _tick(control)
    assert _started(link) == [(7, SHA, "lint")]
    assert {context for _sha, context, *_ in github.statuses} == {"agent/lint", "agent/ci"}
    assert "ci.head_accepted number=7 checks=1" in "\n".join(logs)


def test_a_pull_request_that_is_no_draft_starts_only_the_light_checks(tmp_path: Path) -> None:
    control, link, github, _clock, _logs, _orders = _mixed(tmp_path)
    github.open = [Pull(7, SHA, "develop")]
    for _ in range(3):
        _tick(control)
    assert _started(link) == [(7, SHA, "lint")]


def test_a_label_event_never_ends_restarts_or_hides_a_check_of_the_head(tmp_path: Path) -> None:
    """Light checks run once per head: labels coming and going on a pull request that is no draft change nothing."""
    control, link, github, _clock, _logs, _orders = _mixed(tmp_path)
    for labels in [(), ("bug",), ("ci",), ("ci", "bug"), ()]:
        github.open = [Pull(7, SHA, "develop", labels=labels)]
        _tick(control)
    assert _started(link) == [(7, SHA, "lint")]
    assert link.ops("cancel") == []
    assert [state for state, _text in _statuses(github, "agent/lint")] == ["pending", "pending"]  # queued, running


def test_leaving_draft_never_restarts_the_light_checks_a_head_ran_under_the_label(tmp_path: Path) -> None:
    """The guard marks the pull request ready after the light checks of its labelled draft passed (ADR-889): nothing
    starts, ends or is posted again, so the statuses stay `success` and the pull request stays ready."""
    control, link, github, _clock, _logs, _orders = _mixed(tmp_path)
    github.open = [Pull(7, SHA, "develop", draft=True, labels=("ci",))]
    _tick(control)
    _tick(control)
    link.finish("ck-000000000001")
    _tick(control, poll=False)
    posted = list(github.statuses)
    assert _statuses(github, "agent/ci")[-1] == ("success", "1 of 1 passed")
    for labels in [("ci",), ()]:  # marked ready, then the label removed
        github.open = [Pull(7, SHA, "develop", labels=labels)]
        for _ in range(2):
            _tick(control)
    assert _started(link) == [(7, SHA, "lint")]
    assert link.ops("cancel") == []
    assert github.statuses == posted


def test_a_head_that_never_ran_its_light_checks_starts_them_once_it_is_no_draft(tmp_path: Path) -> None:
    """A draft without `ci` that a person marks ready: the controller starts its light checks (its own run, no GitHub
    run), once."""
    control, link, github, _clock, _logs, _orders = _mixed(tmp_path)
    github.open = [Pull(7, SHA, "develop", draft=True)]
    _tick(control)
    assert _started(link) == []
    github.open = [Pull(7, SHA, "develop")]
    for _ in range(3):
        _tick(control)
    assert _started(link) == [(7, SHA, "lint")]


@pytest.mark.parametrize("statuses", ["checks", "both", "aggregate"])
def test_a_heavy_check_nobody_ordered_posts_no_status_and_keeps_no_aggregate_pending(
    tmp_path: Path, statuses: str
) -> None:
    """The guard marks a pull request ready only while every commit status of its head is `success`: a heavy check that
    no command ordered has no run, so it posts nothing - no `agent/<name>`, no `pending` - and `agent/ci` counts the
    light checks alone and turns `success` once they passed."""
    control, link, github, _clock, _logs, _orders = _mixed(tmp_path, repositories=[_repository(statuses)])
    github.open = [Pull(7, SHA, "develop")]
    _tick(control)
    _tick(control)
    link.finish("ck-000000000001")
    for _ in range(3):
        _tick(control)
    contexts = {context for _sha, context, *_ in github.statuses}
    assert not contexts & {"agent/suite", "agent/e2e"}
    newest = {context: state for _sha, context, state, _description, _url in github.statuses}
    assert newest
    assert set(newest.values()) == {"success"}
    if statuses != "checks":
        assert _aggregates(github)[-1] == ("success", "1 of 1 passed")
    assert [run.check.name for run in control.heads[(REPO, 7)].runs] == ["lint"]


def test_heavy_checks_never_start_by_themselves(tmp_path: Path) -> None:
    """No Review 1 comment (the runner and GitHub both report it), no release rule, no ready for review and no label
    starts a heavy check."""
    rules = [{"head": "develop", "base": "main"}]
    repository = {**config_data()["repositories"][0], "releases": rules}
    control, link, github, _clock, _logs, _orders = _mixed(tmp_path, repositories=[repository])
    github.reviewed.add(SHA)  # the Review 1 comment exists
    github.open = [
        Pull(7, SHA, "develop", draft=True, labels=("ci",)),
        Pull(9, SHA, "main", head_ref="develop", same_repository=True),  # a release rule's head
    ]
    for _ in range(2):
        _tick(control)
    github.open = [
        Pull(7, SHA, "develop", labels=("ci", "unblocks-develop")),  # marked ready
        Pull(9, SHA, "main", head_ref="develop", same_repository=True, labels=("ci",)),
    ]
    for _ in range(3):
        _tick(control)
    assert sorted(_started(link)) == [(7, SHA, "lint"), (9, SHA, "lint")]
    for head in control.heads.values():
        assert [run.check.name for run in head.runs] == ["lint"]
    owners = [body["owner"] for body in link.ops("check")]
    assert sorted(map(str, owners)) == sorted(map(str, [PR_OWNER.body(), FIXED.body()]))


def test_the_manual_command_starts_a_check_for_exactly_that_head(tmp_path: Path) -> None:
    control, link, github, _clock, logs, orders = _ordered(tmp_path)
    github.open = [DRAFT, Pull(8, SHA, "develop", draft=True)]
    _tick(control)
    _tick(control)
    assert _started(link) == []
    orders.append(Order(1, 7, SHA, ("suite",), WALL + 5))
    _tick(control)
    _tick(control)
    assert _started(link) == [(7, SHA, "suite")]
    started = link.ops("check")[-1]
    assert started["key"].startswith(f"{REPO}#7@{SHA}/")
    assert started["check"]["cpus"] == 8
    assert ("pending", "queued") in _statuses(github, "agent/suite")
    assert "ci.order number=7 checks=1" in logs
    _tick(control)
    assert len(_started(link)) == 1  # one command, one start
    orders.append(Order(2, 8, SHA, (), WALL + 6))  # without names it once meant every heavy check
    _tick(control)
    _tick(control)
    assert len(_started(link)) == 1
    assert "ci.order_dropped number=8 reason=no_heavy_checks" in logs
    orders.append(Order(3, 8, SHA, ("suite", "e2e"), WALL + 7))
    _tick(control)
    assert [name for number, _sha, name in _started(link) if number == 8] == ["suite", "e2e"]  # side by side


def test_a_check_ordered_by_hand_still_waits_for_review_1(tmp_path: Path) -> None:
    control, link, github, _clock, _logs, orders = _ordered(tmp_path)
    link.first = {SHA: False}
    orders.append(Order(1, 7, SHA, ("suite",), WALL + 1))
    _tick(control)
    _tick(control)
    assert _started(link) == []
    assert ("pending", "waiting for the defect-free Review 1 comment of this head") in _statuses(github, "agent/suite")
    link.first = {SHA: True}
    _tick(control)
    assert _started(link) == [(7, SHA, "suite")]


def test_a_command_for_another_head_starts_nothing(tmp_path: Path) -> None:
    control, link, github, _clock, logs, orders = _ordered(tmp_path)
    github.open = [Pull(7, NEW, "develop", draft=True)]
    orders.extend(
        [
            Order(1, 7, SHA, ("suite",), WALL + 1),  # an older head of the pull request
            Order(3, 9, NEW, ("suite",), WALL + 1),  # no open pull request 9
        ]
    )
    for _ in range(3):
        _tick(control)
    assert _started(link) == []
    assert logs.count("ci.order_dropped number=7 reason=not_the_head") == 1
    assert "ci.order_dropped number=9 reason=not_the_head" in logs


@pytest.mark.parametrize("action", [False, None])
def test_the_command_works_while_the_hub_offers_no_start_action(tmp_path: Path, action: bool | None) -> None:
    """The switch `ci_start_action` off (`action` false), or a runner that relays no `action`: the comment command
    starts its check as before (docs/platform/pull-request-records.md: it works until the one activation)."""
    control, link, _github, _clock, logs, orders = _ordered(tmp_path)
    link.action = action
    orders.append(Order(1, 7, SHA, ("suite",), WALL + 1))
    for _ in range(3):
        _tick(control)
    assert _started(link) == [(7, SHA, "suite")]
    assert "ci.order number=7 checks=1" in logs


def test_the_command_ends_while_the_hub_offers_the_start_action(tmp_path: Path) -> None:
    """The one activation turns `ci_start_action` on: the comments are not read, a command starts nothing, also not
    after the switch is off again; a later command applies again."""
    control, link, _github, _clock, logs, orders = _ordered(tmp_path)
    reads: list[str] = []

    async def commands(repository: Any) -> Commands:
        if link.action:
            reads.append(repository.key)
        return Commands(tuple(orders))

    control.commands = commands
    link.action = True
    orders.append(Order(1, 7, SHA, ("suite",), WALL + 1))
    for _ in range(3):
        _tick(control)
    assert _started(link) == []
    assert reads == []  # the comments cost no request while they start nothing (ADR-2032 S10)
    assert control.pending == {}
    assert _ledger(control)["seeding"] == [REPO]
    link.action = False  # the way back
    _tick(control)
    assert "ci.orders_seeded commands=1" in logs
    assert _started(link) == []  # the ended command never applies
    orders.append(Order(2, 7, SHA, ("suite",), WALL + 2))
    _tick(control)
    _tick(control)
    assert _started(link) == [(7, SHA, "suite")]


def test_a_command_waits_while_the_start_action_cannot_be_read(tmp_path: Path) -> None:
    """The runner cannot read the hub's starts: whether the action is on is unknown, so a new command waits unseen and
    applies on the first poll whose read says the action is off."""
    control, link, _github, _clock, logs, orders = _ordered(tmp_path)
    link.action = False
    orders.append(Order(1, 7, SHA, ("suite",), WALL + 1))
    link.fail["starts"] = [LinkDown("x"), LinkRefused("hub_unavailable")]
    for _ in range(2):
        _tick(control)
    assert _started(link) == []
    assert not any(line.startswith("ci.order ") for line in logs)
    _tick(control)
    _tick(control)
    assert _started(link) == [(7, SHA, "suite")]
    assert logs.count("ci.order number=7 checks=1") == 1


class RestingLink(FakeLink):
    """The runner's read of the hub's starts rests after a `404` (`agent_runner.ci.starts.OFF_S`): the plain read
    relays `action` false although the hub offers the action already (`on`); only a read with `fresh` asks the hub."""

    def __init__(self) -> None:
        super().__init__()
        self.on = True

    async def call(self, op: str, **body: Any) -> dict[str, Any]:
        if op != "starts":
            return await super().call(op, **body)
        self.calls.append((op, body))
        failing = self.fail.get("fresh") if body.get("fresh") is True else None
        if failing:
            raise failing.pop(0)
        return {"starts": [], "action": self.on and body.get("fresh") is True}


def _fresh_reads(link: Any) -> int:
    return sum(1 for body in link.ops("starts") if body.get("fresh") is True)


def test_a_command_reads_the_start_action_afresh_before_it_starts(tmp_path: Path) -> None:
    """The activation while the runner's read rests: before a new command would start checks, the controller reads
    the action afresh, once per poll and only then, and the command ends instead of starting beside the action."""
    control, _link, _github, _clock, logs, orders = _ordered(tmp_path)
    link = RestingLink()
    control.link = link
    for _ in range(2):
        _tick(control)
    assert _fresh_reads(link) == 0  # no command, no extra read
    orders.extend([Order(1, 7, SHA, ("suite",), WALL + 1), Order(2, 7, SHA, ("e2e",), WALL + 1)])
    _tick(control)
    assert _fresh_reads(link) == 1  # one read for both commands of the poll
    assert logs.count("ci.order_dropped number=7 reason=start_action") == 2
    _tick(control)
    _tick(control)
    assert _fresh_reads(link) == 1
    assert _started(link) == []


def test_a_command_of_another_head_read_while_the_action_is_on_never_applies(tmp_path: Path) -> None:
    """While the action is on, a command of a head that is not the current one is handled at once: when the head is
    pushed back after the way back, it starts nothing."""
    control, link, github, _clock, logs, orders = _ordered(tmp_path)
    link.action = True
    github.open = [Pull(7, NEW, "develop", draft=True)]
    orders.append(Order(1, 7, SHA, ("suite",), WALL + 1))
    for _ in range(2):
        _tick(control)
    assert not any(line.startswith("ci.order_dropped") for line in logs)
    link.action = False  # the way back
    github.open = [DRAFT]  # the head pushed back
    for _ in range(3):
        _tick(control)
    assert _started(link) == []


def test_a_command_of_another_head_read_while_the_read_rests_never_applies(tmp_path: Path) -> None:
    """The two cases together: the activation while the runner's read rests, and a command of another head. Read the
    first time, the command gets a fresh read, is handled while the action is on, and starts nothing after the way
    back when its head is pushed back."""
    control, _link, github, _clock, logs, orders = _ordered(tmp_path)
    link = RestingLink()
    control.link = link
    github.open = [Pull(7, NEW, "develop", draft=True)]
    orders.append(Order(1, 7, SHA, ("suite",), WALL + 1))
    _tick(control)
    assert _fresh_reads(link) == 1
    assert logs.count("ci.order_dropped number=7 reason=start_action") == 1
    link.on = False  # the way back
    github.open = [DRAFT]  # the head pushed back
    for _ in range(3):
        _tick(control)
    assert _started(link) == []


def test_a_command_waits_while_the_fresh_read_fails(tmp_path: Path) -> None:
    """The plain read answers the action off from its rest, the fresh read fails: whether the action is on is
    unknown, so the command stays unseen and starts nothing; the next poll reads afresh again and decides it."""
    control, _link, _github, _clock, logs, orders = _ordered(tmp_path)
    link = RestingLink()
    link.on = False
    link.fail["fresh"] = [LinkDown("x")]
    control.link = link
    orders.append(Order(1, 7, SHA, ("suite",), WALL + 1))
    _tick(control)
    assert not any(line.startswith(("ci.order ", "ci.order_dropped")) for line in logs)
    assert 1 not in control.seen
    for _ in range(3):
        _tick(control)
    assert _fresh_reads(link) == 2
    assert logs.count("ci.order number=7 checks=1") == 1
    assert (7, SHA, "suite") in _started(link)


def test_a_command_of_another_head_gets_a_fresh_read_again_after_a_failed_one(tmp_path: Path) -> None:
    """The fresh read for a command of another head fails: the command stays unseen and out of the dropped ones, so
    the next poll reads afresh again, finds the action on and handles it; after the way back it starts nothing."""
    control, _link, github, _clock, logs, orders = _ordered(tmp_path)
    link = RestingLink()
    link.fail["fresh"] = [LinkDown("x")]
    control.link = link
    github.open = [Pull(7, NEW, "develop", draft=True)]
    orders.append(Order(1, 7, SHA, ("suite",), WALL + 1))
    _tick(control)
    assert 1 not in control.seen
    assert 1 not in control.dropped
    _tick(control)
    assert _fresh_reads(link) == 2
    assert logs.count("ci.order_dropped number=7 reason=start_action") == 1
    link.on = False  # the way back
    github.open = [DRAFT]  # the head pushed back
    for _ in range(3):
        _tick(control)
    assert _started(link) == []


def test_a_command_of_another_head_applies_later_while_the_action_is_off(tmp_path: Path) -> None:
    """While the action is off, a command of a head not yet listed stays unseen as before and applies once its head is
    the current one."""
    control, link, github, _clock, logs, orders = _ordered(tmp_path)
    link.action = False
    orders.append(Order(1, 7, NEW, ("suite",), WALL + 1))
    _tick(control)
    assert logs.count("ci.order_dropped number=7 reason=not_the_head") == 1
    github.open = [Pull(7, NEW, "develop", draft=True)]
    for _ in range(3):
        _tick(control)
    assert _started(link) == [(7, NEW, "suite")]


def _repository(statuses: str) -> dict[str, Any]:
    """The repository of the configuration with the setting `statuses` (`repos.STATUS_MODES`)."""
    return {**config_data()["repositories"][0], "statuses": statuses}


def _restart(control: Controller) -> Controller:
    """A new start of the controller an hour later: the same runner, GitHub and commands, nothing of the old memory;
    the commands were posted before this start."""
    return Controller(
        control.config,
        control.link,
        control.github,
        control.log,
        clock=control.clock,
        wall=lambda: control.wall() + 3600.0,
        commands=control.commands,
    )


def _aggregates(github: Any) -> list[tuple[str, str]]:
    return _statuses(github, "agent/ci")


def _ledger(control: Controller) -> dict[str, Any]:
    data: dict[str, Any] = json.loads(control.ledger.read_text(encoding="utf-8"))
    return data


@pytest.mark.parametrize(("state", "posted", "starts"), [("failed", "failure", 1), ("error", "error", 2)])
@pytest.mark.parametrize("draft", [True, False], ids=["unlabelled-draft", "no-draft"])
@pytest.mark.usefixtures("tick_order")
def test_a_restart_never_starts_an_ordered_check_that_ended_again(
    tmp_path: Path, draft: bool, state: str, posted: str, starts: int
) -> None:
    """The probe of Review 1 of #889: a runner that does not join (the check's key is forgotten after `KEEP_S`, or the
    runner restarted), a command orders `suite`, it ends red, the controller restarts while the command is still among
    the newest comments: `suite` does not start twice, so a flaky failure never comes back `success`. A new comment
    starts it again only after an `error`."""
    control, link, github, _clock, _logs, orders = _ordered(tmp_path)
    github.open = [Pull(7, SHA, "develop", draft=draft)]
    orders.append(Order(1, 7, SHA, ("suite",), WALL + 1))
    _tick(control)
    _tick(control)
    link.finish(_ids(link, 7, SHA)["suite"], state)
    _tick(control, poll=False)
    assert _ledger(control)["orders"] == [{"id": 1, "repo": REPO, "number": 7, "sha": SHA, "names": ["suite"]}]
    restarted = _restart(control)
    for _ in range(3):
        _tick(restarted)
    assert [name for _number, _sha, name in _started(link)].count("suite") == 1
    assert _statuses(github, "agent/suite")[-1][0] == posted
    assert "success" not in [found for found, _text in _statuses(github, "agent/suite")]
    orders.append(Order(2, 7, SHA, ("suite",), WALL + 3600 + 1))  # a person orders it again: a new comment
    _tick(restarted)
    _tick(restarted)
    assert [name for _number, _sha, name in _started(link)].count("suite") == starts


@pytest.mark.usefixtures("tick_order")
def test_a_command_not_applied_yet_survives_a_restart(tmp_path: Path) -> None:
    """A command whose checks could not be added yet (the archive failed) stays pending in the ledger: the restarted
    controller applies it once, though it skips the comment."""
    control, link, github, _clock, _logs, orders = _ordered(tmp_path)
    orders.append(Order(1, 7, SHA, ("lint",), WALL + 1))
    _tick(control)
    _tick(control)
    link.finish("ck-000000000001")
    _tick(control, poll=False)  # every check of the head ended: its archive is gone
    github.fail["archive"] = ["server_error"]
    orders.append(Order(2, 7, SHA, ("suite",), WALL + 1))
    _tick(control)  # the followed head takes the command, its archive fails
    assert control.pending == {(REPO, 7): (SHA, {"suite"})}
    assert _ledger(control)["pending"] == [{"repo": REPO, "number": 7, "sha": SHA, "names": ["suite"]}]
    restarted = _restart(control)
    for _ in range(3):
        _tick(restarted)
    assert [name for _number, _sha, name in _started(link)].count("suite") == 1
    assert restarted.pending == {}
    assert _ledger(restarted)["pending"] == []


@pytest.mark.usefixtures("tick_order")
def test_a_check_running_on_an_unlabelled_draft_comes_back_after_a_restart(tmp_path: Path) -> None:
    """A draft without the label `ci` whose ordered check runs while the controller restarts: the ledger names the
    check, so the head is followed again and the check ends with its result instead of staying `pending` for ever. It is
    not started again."""
    control, link, github, _clock, _logs, orders = _ordered(tmp_path)
    orders.append(Order(1, 7, SHA, ("suite",), WALL + 1))
    _tick(control)
    _tick(control)
    assert _started(link) == [(7, SHA, "suite")]
    restarted = _restart(control)
    _tick(restarted)
    head = restarted.heads[(REPO, 7)]
    assert [(run.check.name, run.state, run.check_id) for run in head.runs] == [("suite", "running", "ck-000000000001")]
    assert restarted.orphans == []
    link.finish("ck-000000000001", "failed")
    _tick(restarted, poll=False)
    assert _statuses(github, "agent/suite")[-1][0] == "failure"
    assert _started(link) == [(7, SHA, "suite")]


@pytest.mark.parametrize("draft", [True, False], ids=["unlabelled-draft", "no-draft"])
@pytest.mark.usefixtures("tick_order")
def test_a_held_check_queues_again_after_a_restart(tmp_path: Path, draft: bool) -> None:
    """Review 2 of #889, finding 2.4: an ordered check that waited for Review 1 at the restart queues again (with the
    head's archive) instead of staying `pending` for ever, and starts once the Review 1 comment exists - once."""
    control, link, github, _clock, _logs, orders = _ordered(tmp_path)
    link.first = {SHA: False}
    link.fits = {4: False}  # the other checks of the pull request that is no draft stay queued
    github.open = [Pull(7, SHA, "develop", draft=draft)]
    orders.append(Order(1, 7, SHA, ("suite",), WALL + 1))
    _tick(control)
    _tick(control)
    assert [entry["checks"]["suite"] for entry in _ledger(control)["heads"]] == [None]
    restarted = _restart(control)
    _tick(restarted)
    head = restarted.heads[(REPO, 7)]
    assert ("suite", "queued") in [(run.check.name, run.state) for run in head.runs]
    assert head.archive is not None
    assert _statuses(github, "agent/suite")[-1] == ("pending", HELD)
    link.first = {SHA: True}
    _tick(restarted)
    _tick(restarted)
    assert [name for _number, _sha, name in _started(link)].count("suite") == 1


def test_a_command_for_a_head_newer_than_the_poll_applies_once_the_head_is_listed(tmp_path: Path) -> None:
    """Review 2 of #889, finding 2.2: a push and its command between the poll's two reads - the list of pull requests
    still names the older head - is not lost: it starts nothing on the older head and applies once the new head is
    listed."""
    control, link, github, _clock, logs, orders = _ordered(tmp_path)
    _tick(control)
    orders.append(Order(1, 7, NEW, ("suite",), WALL + 1))  # names the head the next list will show
    _tick(control)
    _tick(control)
    assert logs.count("ci.order_dropped number=7 reason=not_the_head") == 1  # logged once, read again every poll
    assert 1 not in control.seen
    github.open = [Pull(7, NEW, "develop", draft=True)]
    _tick(control)
    _tick(control)
    assert _started(link) == [(7, NEW, "suite")]


@pytest.mark.usefixtures("tick_order")
def test_an_orphan_ended_with_the_setting_aggregate_ends_the_heavy_checks_own_status(tmp_path: Path) -> None:
    """Review 2 of #889, finding 2.5: with `statuses` = `aggregate` a controller from before ADR-4552 posted a heavy
    check's own `agent/<name>` and names it in its ledger (`own`); when a restart finds the head superseded, that status
    ends `error` as well instead of staying `pending`."""
    control, link, github, _clock, _logs, _orders = _mixed(tmp_path, repositories=[_repository("aggregate")])
    github.open = [Pull(7, SHA, "develop")]
    _tick(control)
    _tick(control)
    data = _ledger(control)
    [entry] = data["heads"]
    assert entry["own"] == []  # not the light check: no own status
    entry["checks"]["suite"], entry["own"], entry["ordered"] = "ck-0000000000aa", ["suite"], ["suite"]
    control.ledger.write_text(json.dumps(data), encoding="utf-8")
    restarted = _restart(control)
    github.open = [Pull(7, NEW, "develop")]
    _tick(restarted)
    assert {(body["check_id"], body["reason"]) for body in link.ops("cancel")} == {
        ("ck-000000000001", "superseded"),
        ("ck-0000000000aa", "superseded"),
    }
    old = [(context, state) for sha, context, state, _description, _url in github.statuses if sha == SHA]
    assert old[-2:] == [("agent/suite", "error"), ("agent/ci", "error")]
    assert ("agent/lint", "error") not in old


def test_a_running_light_check_keeps_no_vm_when_its_pull_request_becomes_an_unlabelled_draft(tmp_path: Path) -> None:
    """Review 2 of #889, finding 2.6: the light check of a labelled draft runs; the label is removed - it is stopped in
    the runner and waits; the label set again starts it under a new key, so the runner does not join the stopped
    check."""
    control, link, github, _clock, logs, _orders = _mixed(tmp_path)
    github.open = [Pull(7, SHA, "develop", draft=True, labels=("ci",))]
    _tick(control)
    _tick(control)
    assert _started(link) == [(7, SHA, "lint")]
    github.open = [Pull(7, SHA, "develop", draft=True)]
    _tick(control)
    assert link.ops("cancel") == [{"check_id": "ck-000000000001", "reason": "stopped"}]
    assert "ci.check_paused number=7 check=lint check_id=ck-000000000001" in logs
    assert _statuses(github, "agent/lint")[-1] == ("pending", PAUSED)
    assert [(run.state, run.check_id, run.attempt) for run in control.heads[(REPO, 7)].runs] == [("queued", None, 1)]
    _tick(control)
    assert len(link.ops("cancel")) == 1
    github.open = [Pull(7, SHA, "develop", draft=True, labels=("ci",))]
    _tick(control)
    assert _started(link) == [(7, SHA, "lint"), (7, SHA, "lint")]
    assert link.ops("check")[-1]["key"].endswith("/lint#1")


def test_a_check_waiting_for_room_names_its_reason_again_when_its_label_comes_back(tmp_path: Path) -> None:
    """Regression of 2026-12-22: a light check of a labelled draft waits for room and says so; the label is removed -
    it is paused and its wait ends (`Controller._unwait`); the label set again with still no room - its status names
    the reason again, since the new wait began, instead of falling back to a plain "queued"."""
    control, link, github, _clock, _logs, _orders = _mixed(tmp_path)
    wall = [WALL]
    control.wall = lambda: wall[0]
    link.fits = {4: False}
    labelled = [Pull(7, SHA, "develop", draft=True, labels=("ci",))]
    github.open = labelled
    _tick(control)
    _tick(control)
    room = "queued: no room for a 4-core CI VM on this device"
    assert _statuses(github, "agent/lint")[-1] == ("pending", f"{room} since 13:46 UTC")
    run = control.heads[(REPO, 7)].runs[0]
    assert run.wait_since == WALL
    github.open = [Pull(7, SHA, "develop", draft=True)]
    _tick(control)
    assert _statuses(github, "agent/lint")[-1] == ("pending", PAUSED)
    paused = control.heads[(REPO, 7)].runs[0]  # the same run, read again (its fields as they are now)
    assert paused is run
    assert (paused.waiting, paused.wait_since, paused.wait_at) == (None, None, None)
    wall[0] = WALL + 3600.0
    github.open = labelled
    _tick(control)
    assert _started(link) == []
    assert _statuses(github, "agent/lint")[-1] == ("pending", f"{room} since 14:46 UTC")
    assert run.wait_since == WALL + 3600.0


def test_a_light_check_a_command_names_runs_on_an_unlabelled_draft(tmp_path: Path) -> None:
    """Review 2 of #889, finding 2.7: a command naming a light check on a draft without the label `ci` starts it - it
    is not paused for ever - and it is not stopped while the pull request stays such a draft."""
    control, link, github, _clock, _logs, orders = _mixed(tmp_path)
    github.open = [Pull(7, SHA, "develop", draft=True)]
    orders.append(Order(1, 7, SHA, ("lint",), WALL + 1))
    _tick(control)
    _tick(control)
    assert _started(link) == [(7, SHA, "lint")]
    assert PAUSED not in [text for _state, text in _statuses(github, "agent/lint")]
    _tick(control)
    assert link.ops("cancel") == []


def test_a_command_starts_a_light_check_queued_and_paused_on_an_unlabelled_draft(tmp_path: Path) -> None:
    """Post-merge Review 1 of #895, defect 1 (queued): `lint` is queued on a pull request that then becomes a draft
    without the label `ci` (paused); `/agent-ci run <sha> lint` starts it."""
    control, link, github, _clock, _logs, orders = _mixed(tmp_path)
    link.fits = {4: False}
    github.open = [Pull(7, SHA, "develop")]
    _tick(control)
    github.open = [Pull(7, SHA, "develop", draft=True)]
    link.fits = {}
    _tick(control)
    assert _started(link) == []
    assert _statuses(github, "agent/lint")[-1] == ("pending", PAUSED)
    orders.append(Order(1, 7, SHA, ("lint",), WALL + 1))
    _tick(control)
    assert _started(link) == [(7, SHA, "lint")]
    assert control.heads[(REPO, 7)].runs[0].ordered
    _tick(control)
    assert link.ops("cancel") == []  # ordered: not stopped while the pull request stays such a draft


def test_a_command_starts_a_light_check_stopped_on_an_unlabelled_draft_again(tmp_path: Path) -> None:
    """Post-merge Review 1 of #895, defect 1 (running): `lint` runs on a labelled draft, the label is removed and
    `_pause` stops it; `/agent-ci run <sha> lint` starts it again under its new key."""
    control, link, github, _clock, _logs, orders = _mixed(tmp_path)
    github.open = [Pull(7, SHA, "develop", draft=True, labels=("ci",))]
    _tick(control)
    _tick(control)
    github.open = [Pull(7, SHA, "develop", draft=True)]
    _tick(control)
    assert link.ops("cancel") == [{"check_id": "ck-000000000001", "reason": "stopped"}]
    orders.append(Order(1, 7, SHA, ("lint",), WALL + 1))
    _tick(control)
    assert _started(link) == [(7, SHA, "lint"), (7, SHA, "lint")]
    assert link.ops("check")[-1]["key"].endswith("/lint#1")
    link.finish("ck-000000000001", "cancelled", reason="stopped")
    link.finish("ck-000000000002")
    _tick(control)
    assert _statuses(github, "agent/lint")[-1][0] == "success"
    assert len(link.ops("cancel")) == 1


@pytest.mark.parametrize("ledger", ["with-queued_at", "older-ledger"])
@pytest.mark.usefixtures("tick_order")
def test_a_head_resumed_on_an_unlabelled_draft_reports_a_valid_queued_at(tmp_path: Path, ledger: str) -> None:
    """Review 2 of #895, finding 1: a head followed again after a restart only for its orphan (an unlabelled draft) got
    no run of its own, so its reports had an empty `queued_at`, which the runner refuses (`area.TIME`; the fake link
    refuses it the same way). It takes the ledger's time, or now for a ledger that has none."""
    control, link, _github, _clock, logs, orders = _ordered(tmp_path)
    orders.append(Order(1, 7, SHA, ("suite",), WALL + 1))
    _tick(control)
    _tick(control)
    queued = control.heads[(REPO, 7)].queued_at
    data = _ledger(control)
    assert [entry["queued_at"] for entry in data["heads"]] == [queued]
    if ledger == "older-ledger":
        for entry in data["heads"]:
            del entry["queued_at"]
        control.ledger.write_text(json.dumps(data), encoding="utf-8")
    reported = len(link.ops("report"))
    restarted = _restart(control)
    _tick(restarted)
    after = [body["queued_at"] for body in link.ops("report")[reported:]]
    assert after
    assert all(TIME.fullmatch(value) for value in after)
    if ledger == "with-queued_at":
        assert set(after) == {queued}
    assert not any(line.startswith("ci.report_refused") for line in logs)


@pytest.mark.usefixtures("tick_order")
def test_a_ledger_without_orders_replays_no_command_after_the_deploy(tmp_path: Path) -> None:
    """Review 2 of #895, finding 7: a ledger written before the handled commands were kept has no `orders`; the first
    start after the deploy marks the commands of its first successful and complete read handled without applying
    them, so `suite` does not start again. A new comment still applies."""
    control, link, _github, _clock, logs, orders = _ordered(tmp_path)
    orders.append(Order(1, 7, SHA, ("suite",), WALL + 1))
    _tick(control)
    _tick(control)
    link.finish("ck-000000000001", "error")  # the one end a command runs again
    _tick(control, poll=False)
    data = _ledger(control)
    del data["orders"], data["pending"]  # as a start before #895 wrote it
    control.ledger.write_text(json.dumps(data), encoding="utf-8")
    restarted = _restart(control)
    for _ in range(3):
        _tick(restarted)
    assert [name for _number, _sha, name in _started(link)].count("suite") == 1
    assert "ci.orders_seeded commands=1" in logs
    assert list(restarted.handled) == [1]
    assert restarted.seeding == set()
    orders.append(Order(2, 7, SHA, ("suite",), WALL + 3600 + 1))
    _tick(restarted)
    _tick(restarted)
    assert [name for _number, _sha, name in _started(link)].count("suite") == 2


@pytest.mark.usefixtures("tick_order")
def test_the_seeding_survives_a_restart_before_its_first_read(tmp_path: Path) -> None:
    """Review 2 of #900, D2: the first start after the deploy finds a ledger without `orders`, but its first read of
    the commands fails; it writes the repository as still seeding. The next start reads the commands successfully and
    completely and marks them handled without applying them: `suite`, which ran and ended `error` before the deploy,
    does not start again."""
    control, link, _github, _clock, logs, orders = _ordered(tmp_path)
    orders.append(Order(1, 7, SHA, ("suite",), WALL + 1))
    _tick(control)
    _tick(control)
    link.finish("ck-000000000001", "error")
    _tick(control, poll=False)
    data = _ledger(control)
    del data["orders"], data["pending"], data["seeding"]  # as a start before #895 wrote it
    control.ledger.write_text(json.dumps(data), encoding="utf-8")
    first = _restart(control)
    reader = first.commands

    async def failing(repository: Any) -> Commands:
        raise GitHubUnavailable("server_error")

    first.commands = failing
    _tick(first)
    assert first.seeding == {REPO}
    assert _ledger(first)["seeding"] == [REPO]
    second = _restart(first)
    second.commands = reader
    for _ in range(3):
        _tick(second)
    assert [name for _number, _sha, name in _started(link)].count("suite") == 1
    assert "ci.orders_seeded commands=1" in logs
    assert _ledger(second)["seeding"] == []


def test_the_ledger_leaves_out_seeding_that_does_not_fit(tmp_path: Path) -> None:
    control, _link, _github, _clock, _logs, _orders = _mixed(tmp_path)
    seeding = [REPO.upper(), "example-org/unknown", 3]
    control.ledger.write_text(
        json.dumps({"heads": [], "cancels": {}, "orders": [], "pending": [], "seeding": seeding}), encoding="utf-8"
    )
    asyncio.run(control.advance())
    assert control.seeding == {REPO}
    other, _link2, _github2, _clock2, _logs2, _orders2 = _mixed(tmp_path / "other")
    other.ledger.write_text(json.dumps({"heads": [], "cancels": {}, "orders": [], "seeding": "x"}), encoding="utf-8")
    asyncio.run(other.advance())
    assert other.seeding == set()


@pytest.mark.usefixtures("tick_order")
def test_seeding_keeps_the_bound_of_the_handled_commands(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from agent_runner.ci import controller as module  # noqa: PLC0415

    control, link, _github, _clock, logs, orders = _ordered(tmp_path)
    monkeypatch.setattr(module, "ORDERS_SEEN_MAX", 2)
    orders.extend(Order(ident, 7, SHA, ("suite",), WALL + 1) for ident in range(1, 4))
    control.ledger.write_text(json.dumps({"heads": [], "cancels": {}}), encoding="utf-8")  # a ledger before #895
    _tick(control)
    assert "ci.orders_seeded commands=3" in logs
    assert (list(control.seen), list(control.handled)) == ([2, 3], [2, 3])
    assert _started(link) == []


@pytest.mark.usefixtures("tick_order")
def test_a_restart_does_not_attribute_a_draft_whose_light_checks_are_only_paused(tmp_path: Path) -> None:
    """Review 2 of #895, finding 8: the ledger names only a paused light check of an unlabelled draft (queued, never
    started, not ordered); after a restart the draft is not attributed and its archive is not fetched (ADR-889 rule 1);
    the orphan stays in the ledger until the label later starts the check."""
    control, link, github, _clock, logs, _orders = _mixed(tmp_path)
    link.fits = {4: False}
    github.open = [Pull(7, SHA, "develop", draft=True, labels=("ci",))]
    _tick(control)
    github.open = [Pull(7, SHA, "develop", draft=True)]
    _tick(control)
    assert [entry["checks"] for entry in _ledger(control)["heads"]] == [{"lint": None}]
    pulls, archives = len(link.ops("pull")), len(github.archives)
    restarted = _restart(control)
    link.fits = {}
    _tick(restarted)
    _tick(restarted)
    assert len(link.ops("pull")) == pulls
    assert len(github.archives) == archives
    assert [orphan.number for orphan in restarted.orphans] == [7]  # kept, not followed
    assert restarted.heads == {}
    assert not any(line.startswith("ci.orphan_ended") for line in logs)
    github.open = [Pull(7, SHA, "develop", draft=True, labels=("ci",))]
    _tick(restarted)
    _tick(restarted)
    assert _started(link) == [(7, SHA, "lint")]
    assert restarted.orphans == []


@pytest.mark.parametrize("due", [False, True], ids=["tick-not-due", "tick-due-at-the-first-pull"])
@pytest.mark.parametrize("way", ["label", "command"])
@pytest.mark.usefixtures("tick_order")
def test_a_stopped_light_check_restarts_under_its_new_key_after_a_restart(tmp_path: Path, way: str, due: bool) -> None:
    """Review 1 of #900: `lint` runs on a labelled draft, the label is removed and `_pause` stops it (`attempts`
    {lint: 1}); the controller restarts; the label set again (or a command naming `lint`) starts it under
    `.../lint#1`, so the runner never joins the stopped check (its key is kept for `KEEP_S`). Review 1 pass 2 of #900:
    also when the clock passed `TICK_S` before that poll, so the service's tick runs right after the first pull request
    (`_between`), before the poll settles the orphans - `_grow` adopts the orphan before it creates the run."""
    control, link, github, clock, _logs, orders = _mixed(tmp_path)
    github.open = [Pull(7, SHA, "develop", draft=True, labels=("ci",))]
    _tick(control)
    _tick(control)
    github.open = [Pull(7, SHA, "develop", draft=True)]
    _tick(control)
    assert link.ops("cancel") == [{"check_id": "ck-000000000001", "reason": "stopped"}]
    assert [entry["attempts"] for entry in _ledger(control)["heads"]] == [{"lint": 1}]
    restarted = _restart(control)
    _tick(restarted)
    assert [orphan.attempts for orphan in restarted.orphans] == [(("lint", 1),)]
    if way == "label":
        github.open = [Pull(7, SHA, "develop", draft=True, labels=("ci",))]
    else:
        orders.append(Order(1, 7, SHA, ("lint",), WALL + 3600 + 1))
    if due:
        clock[0] += TICK_S + 1
    _tick(restarted)
    _tick(restarted)
    assert [body["key"].rsplit("/", 1)[1] for body in link.ops("check")] == ["lint", "lint#1"]


@pytest.mark.usefixtures("tick_order")
def test_an_orphan_of_a_followed_head_under_the_same_definition_is_adopted_not_ended(tmp_path: Path) -> None:
    """The orphan of a head this start already follows under the same definition (its acceptance took no orphan, for
    example because the orphan arrived after it) stays until the head's next `_grow` takes it over: its started
    check is followed, not cancelled and not started again."""
    control, link, _github, _clock, logs, orders = _ordered(tmp_path)
    orders.append(Order(1, 7, SHA, ("lint",), WALL + 1))
    _tick(control)
    _tick(control)
    head = control.heads[(REPO, 7)]
    control.orphans = [Orphan(REPO, 7, SHA, head.version, (("suite", "ck-0000000000aa"),), ordered=("suite",))]
    link.results["ck-0000000000aa"] = {"state": "running"}
    _tick(control)
    assert control.orphans == []
    assert [(run.check.name, run.state, run.check_id) for run in head.runs if run.check.name == "suite"] == [
        ("suite", "running", "ck-0000000000aa")
    ]
    assert link.ops("cancel") == []
    assert "suite" not in [name for _number, _sha, name in _started(link)]
    assert not any(line.startswith("ci.orphan_ended") for line in logs)


def test_a_stopped_attempt_is_audited_and_waits_from_its_stop(tmp_path: Path) -> None:
    """Review 2 of #895, observation 2: the attempt `_pause` stops is audited `ended` (`cancelled`, `stopped`) like
    every check that ends, and the next attempt counts its wait from the stop."""
    control, link, github, clock, _logs, _orders = _mixed(tmp_path)
    github.open = [Pull(7, SHA, "develop", draft=True, labels=("ci",))]
    _tick(control)
    _tick(control)
    clock[0] += 50.0
    github.open = [Pull(7, SHA, "develop", draft=True)]
    _tick(control)
    ended = [audit["detail"] for audit in link.audits if audit["detail"]["stage"] == "ended"]
    assert [(detail["result"], detail["reason"]) for detail in ended] == [("cancelled", "stopped")]
    run = control.heads[(REPO, 7)].runs[0]
    assert (run.state, run.reason, run.audited, run.queued_at) == ("queued", None, False, clock[0])
    github.open = [Pull(7, SHA, "develop", draft=True, labels=("ci",))]
    _tick(control)
    link.finish("ck-000000000002")
    _tick(control, poll=False)
    ended = [audit["detail"] for audit in link.audits if audit["detail"]["stage"] == "ended"]
    assert [detail["result"] for detail in ended] == ["cancelled", "passed"]


def test_a_command_does_not_start_a_check_that_ended_again(tmp_path: Path) -> None:
    """The command marks only open runs: a light check that passed on the head is not started twice."""
    control, link, github, _clock, _logs, orders = _mixed(tmp_path)
    github.open = [Pull(7, SHA, "develop")]
    _tick(control)
    _tick(control)
    link.finish("ck-000000000001")
    _tick(control, poll=False)
    orders.append(Order(1, 7, SHA, ("lint",), WALL + 1))
    _tick(control)
    _tick(control)
    assert _started(link) == [(7, SHA, "lint")]
    assert not control.heads[(REPO, 7)].runs[0].ordered


@pytest.mark.usefixtures("tick_order")
def test_a_restart_keeps_what_a_command_ordered_and_how_often_a_check_was_stopped(tmp_path: Path) -> None:
    """The ledger keeps `ordered` and `attempts`: a light check a command ordered on an unlabelled draft stays ordered
    after a restart, and a stopped light check starts after a restart under its new key."""
    control, link, github, _clock, _logs, orders = _mixed(tmp_path)
    link.fits = {4: False}
    github.open = [Pull(7, SHA, "develop", draft=True), Pull(8, SHA, "develop", draft=True, labels=("ci",))]
    orders.append(Order(1, 7, SHA, ("lint",), WALL + 1))
    _tick(control)
    control.heads[(REPO, 8)].runs[0].attempt = 2  # stopped twice before
    _tick(control)
    entries = {entry["number"]: entry for entry in _ledger(control)["heads"]}
    assert (entries[7]["ordered"], entries[8]["attempts"]) == (["lint"], {"lint": 2})
    restarted = _restart(control)
    _tick(restarted)
    link.fits = {}
    _tick(restarted)
    keys = sorted((body["head"]["number"], body["key"].rsplit("/", 1)[1]) for body in link.ops("check"))
    assert keys == [(7, "lint"), (8, "lint#2")]


@pytest.mark.usefixtures("tick_order")
def test_a_handled_command_is_forgotten_once_the_read_no_longer_returns_it(tmp_path: Path) -> None:
    """A handled command stays in the ledger while the read of the newest comments returns it - also when its head is
    no longer the head - and a failed read forgets nothing; once a complete read no longer returns it, it is
    forgotten."""
    control, _link, github, _clock, _logs, orders = _mixed(tmp_path)
    github.open = [Pull(7, SHA, "develop")]
    orders.append(Order(1, 7, SHA, ("suite",), WALL + 1))
    _tick(control)
    _tick(control)
    assert list(control.handled) == [1]
    github.open = [Pull(7, NEW, "develop")]
    _tick(control)
    assert list(control.handled) == [1]  # its head may come back (a push back, a reopen)
    reader = control.commands

    async def failing(repository: Any) -> Commands:
        raise GitHubUnavailable("server_error")

    control.commands = failing
    _tick(control)
    assert list(control.handled) == [1]
    control.commands = reader
    orders.clear()  # the comment fell out of the newest 100
    _tick(control)
    assert control.handled == {}
    assert _ledger(control)["orders"] == []
    assert 1 in control.seen  # still not applied again in this start


@pytest.mark.parametrize("way", ["closed-and-reopened", "pushed-over-and-back"])
@pytest.mark.usefixtures("tick_order")
def test_a_restart_never_replays_a_command_whose_head_comes_back(tmp_path: Path, way: str) -> None:
    """Post-merge Review 1 of #895, defect 2: `suite` was ordered and ended `error`; the pull request is closed (or its
    head pushed over), the controller restarts, and the pull request is reopened with the same head (or the head pushed
    back) while the comment is still among the newest 100: `suite` does not start a second time without a new
    comment."""
    control, link, github, _clock, _logs, orders = _ordered(tmp_path)
    orders.append(Order(1, 7, SHA, ("suite",), WALL + 1))
    _tick(control)
    _tick(control)
    link.finish("ck-000000000001", "error")
    _tick(control, poll=False)
    github.open = [] if way == "closed-and-reopened" else [Pull(7, NEW, "develop", draft=True)]
    _tick(control)
    restarted = _restart(control)
    _tick(restarted)
    github.open = [DRAFT]
    for _ in range(3):
        _tick(restarted)
    assert _started(link) == [(7, SHA, "suite")]


@pytest.mark.usefixtures("tick_order")
def test_the_ledger_leaves_out_commands_that_do_not_fit(tmp_path: Path) -> None:
    control, _link, _github, _clock, _logs, _orders = _mixed(tmp_path)
    good = {"id": 5, "repo": REPO.upper(), "number": 7, "sha": SHA, "names": ["suite"]}
    orders = [
        good,
        "not an object",
        {**good, "id": True},
        {**good, "id": "6"},
        {**good, "id": 6, "repo": "example-org/unknown"},
        {**good, "id": 6, "repo": 3},
        {**good, "id": 6, "number": True},
        {**good, "id": 6, "number": 0},
        {**good, "id": 6, "sha": "x"},
        {**good, "id": 6, "names": "suite"},
        {**good, "id": 6, "names": ["Bad Name"]},
        {**good, "id": 6, "names": [3]},
    ]
    pending = [
        {"repo": REPO, "number": 8, "sha": SHA, "names": ["*", "suite"]},
        {"repo": REPO, "number": 9, "sha": SHA, "names": []},
        {"repo": REPO, "number": 10, "sha": SHA, "names": ["*"]},  # every heavy check, once
        {"repo": REPO, "number": 11, "sha": SHA, "names": "suite"},
        {"repo": REPO, "number": 12, "sha": SHA, "names": [3]},
        {"repo": "example-org/unknown", "number": 9, "sha": SHA, "names": ["suite"]},
        "not an object",
    ]
    text = json.dumps({"heads": [], "cancels": {}, "orders": orders, "pending": pending})
    control.ledger.write_text(text, encoding="utf-8")
    asyncio.run(control.advance())
    assert control.handled == {5: (REPO, 7, SHA, ("suite",))}
    assert control.seen == {5: None}
    assert control.pending == {(REPO, 8): (SHA, {"suite"})}


@pytest.mark.parametrize(("statuses", "context"), [("checks", "agent/suite"), ("aggregate", "agent/ci")])
@pytest.mark.usefixtures("tick_order")
def test_a_check_running_at_a_restart_comes_back_from_the_ledger_without_its_command(
    tmp_path: Path, statuses: str, context: str
) -> None:
    """The restarted controller no longer reads the command, but the ledger names the check the earlier start had
    started: it is followed again and ends with its result, so neither its own status nor `agent/ci` stays
    `pending`."""
    control, link, github, _clock, _logs, orders = _ordered(tmp_path, repositories=[_repository(statuses)])
    orders.append(Order(1, 7, SHA, ("suite",), WALL + 1))
    _tick(control)
    _tick(control)
    assert _statuses(github, context)[-1][0] == "pending"
    orders.clear()
    restarted = _restart(control)
    _tick(restarted)
    assert [run.check.name for run in restarted.heads[(REPO, 7)].runs] == ["suite"]
    link.finish("ck-000000000001", "failed")
    _tick(restarted, poll=False)
    assert _statuses(github, context)[-1][0] == "failure"
    assert _started(link) == [(7, SHA, "suite")]


def test_a_command_on_a_draft_without_the_label_starts_only_what_it_names(tmp_path: Path) -> None:
    control, link, _github, _clock, _logs, orders = _ordered(tmp_path)
    orders.append(Order(1, 7, SHA, ("suite",), WALL + 1))
    _tick(control)
    _tick(control)
    assert _started(link) == [(7, SHA, "suite")]


@pytest.mark.parametrize("statuses", ["aggregate", "both"])
def test_an_aggregate_of_one_ordered_check_alone_never_turns_success(tmp_path: Path, statuses: str) -> None:
    """Post-merge Review 2 of #889: on a draft without the label `ci` a command runs only `suite`, and it passes. The
    merge gate takes `agent/ci` `success` for every required check, so `agent/ci` stays `pending` while another light
    check has no run - also once the draft is marked ready, until the next poll queues them; it turns `success` once
    they passed too."""
    control, link, github, _clock, _logs, orders = _ordered(tmp_path, repositories=[_repository(statuses)])
    orders.append(Order(1, 7, SHA, ("suite",), WALL + 1))
    _tick(control)
    _tick(control)
    assert _started(link) == [(7, SHA, "suite")]
    link.finish("ck-000000000001")
    _tick(control, poll=False)
    assert _aggregates(github)[-1] == ("pending", f"1 of 1 passed; 2 light not started: {PAUSED}")
    github.open = [Pull(7, SHA, "develop")]  # marked ready
    _tick(control)
    _tick(control)
    assert _started(link) == [(7, SHA, "suite"), (7, SHA, "lint"), (7, SHA, "e2e")]
    assert _aggregates(github)[-1][0] == "pending"
    link.finish("ck-000000000002")
    link.finish("ck-000000000003")
    _tick(control, poll=False)
    assert _aggregates(github)[-1] == ("success", "3 of 3 passed")


def test_a_superseded_head_whose_light_checks_never_ran_ends_its_aggregate(tmp_path: Path) -> None:
    """A head whose ordered check passed but whose other light checks never ran has no final aggregate: when a newer
    head supersedes it, its `agent/ci` ends `error` instead of staying `pending`."""
    control, link, github, _clock, _logs, orders = _ordered(tmp_path)
    orders.append(Order(1, 7, SHA, ("suite",), WALL + 1))
    _tick(control)
    _tick(control)
    link.finish("ck-000000000001")
    _tick(control, poll=False)
    github.open = [Pull(7, NEW, "develop", draft=True)]
    _tick(control)
    old = [(state, text) for sha, context, state, text, _url in github.statuses if sha == SHA and context == "agent/ci"]
    assert old[-1][0] == "error"
    assert old[-1][1].endswith("superseded by a newer head")


def test_a_superseded_head_keeps_the_failure_of_its_ordered_check_while_the_others_never_ran(
    tmp_path: Path,
) -> None:
    """Review 1 of #925: a command runs only `suite` on a draft without the label `ci`, and it fails; `agent/ci` is
    `failure`, a final word. When a newer head supersedes the head, that `failure` stays - it is not overwritten with
    `error`, although the light check `lint` never ran."""
    control, link, github, _clock, _logs, orders = _ordered(tmp_path)
    orders.append(Order(1, 7, SHA, ("suite",), WALL + 1))
    _tick(control)
    _tick(control)
    link.finish("ck-000000000001", "failed")
    _tick(control, poll=False)
    assert _aggregates(github)[-1][0] == "failure"
    github.open = [Pull(7, NEW, "develop", draft=True)]
    _tick(control)
    old = [state for sha, context, state, _text, _url in github.statuses if sha == SHA and context == "agent/ci"]
    assert old[-1] == "failure"
    assert "error" not in old


def test_a_newer_head_cancels_the_checks_of_the_older_one_at_once(tmp_path: Path) -> None:
    control, link, github, _clock, _logs, _orders = _ordered(tmp_path)
    github.open = [Pull(7, SHA, "develop")]
    link.fits = {4: False}
    _tick(control)
    _tick(control)
    assert _started(link) == [(7, SHA, "suite")]  # the others wait for room
    github.open = [Pull(7, NEW, "develop")]
    asyncio.run(control.poll())  # the same poll that sees the new head ends every check of the old one
    assert link.ops("cancel") == [{"check_id": "ck-000000000001", "reason": "superseded"}]  # the running one
    old = [(context, state) for sha, context, state, _description, _url in github.statuses if sha == SHA]
    assert ("agent/lint", "error") in old
    assert ("agent/suite", "error") in old
    assert ("agent/e2e", "error") in old  # the waiting ones end as well
    assert control.heads[(REPO, 7)].sha == NEW
    link.fits = {}
    _tick(control, poll=False)
    assert _started(link)[1:] == [(7, NEW, "lint"), (7, NEW, "suite"), (7, NEW, "e2e")]


def test_a_head_with_heavy_checks_only_is_followed_without_a_run(tmp_path: Path) -> None:
    """A definition without `kind` (every check heavy, as a private tools repository has it): the head is followed,
    nothing runs and no status is written, also when a person's command names a check (ADR-4552)."""
    control, link, github, _clock, logs, orders = _mixed(tmp_path)
    github.files["develop"] = json.dumps({"checks": [{"name": "suite", "command": "pytest", "cpus": 4}]}).encode()
    github.open = [Pull(7, SHA, "develop")]
    for order in [None, Order(1, 7, SHA, (), WALL + 1), Order(2, 7, SHA, ("suite",), WALL + 2)]:
        orders += [] if order is None else [order]
        _tick(control)
        _tick(control)
        assert link.ops("check") == []
        assert link.audits == []
        assert github.statuses == []
        assert github.archives == []
    assert "ci.head_without_started_checks number=7 heavy=1 light=1" in logs
    assert control.pending == {}


def test_a_pending_command_follows_its_head_and_its_pull_request(tmp_path: Path) -> None:
    """A command whose head could not be accepted yet (the archive failed) stays pending; a newer head drops it, a newer
    command for the newer head replaces it, and a closed pull request drops it."""
    control, link, github, _clock, _logs, orders = _ordered(tmp_path)
    github.fail["archive"] = ["server_error"] * 3
    orders.append(Order(1, 7, SHA, ("suite",), WALL + 1))
    _tick(control)
    assert control.pending == {(REPO, 7): (SHA, {"suite"})}
    github.open = [Pull(7, NEW, "develop", draft=True)]
    orders.append(Order(2, 7, NEW, ("e2e",), WALL + 2))
    _tick(control)  # the command for the new head replaces the one for the old head; the archive fails again
    assert control.pending == {(REPO, 7): (NEW, {"e2e"})}
    github.open = [Pull(7, SHA, "develop", draft=True)]
    _tick(control)  # the head moved: the pending command names another head
    assert control.pending == {}
    orders.append(Order(3, 7, SHA, ("suite",), WALL + 3))
    _tick(control)
    assert control.pending == {(REPO, 7): (SHA, {"suite"})}
    github.open = []
    _tick(control)
    assert control.pending == {}
    assert link.ops("check") == []


def test_a_failed_read_of_the_commands_and_the_bound_of_the_handled_ones(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agent_runner.ci import controller as module  # noqa: PLC0415

    control, link, github, _clock, logs, orders = _mixed(tmp_path)
    github.open = [Pull(7, SHA, "develop")]

    async def failing(repository: Any) -> Commands:
        raise GitHubUnavailable("rate_limited")

    reader = control.commands
    control.commands = failing
    _tick(control)
    assert "ci.github_failed call=orders error=rate_limited" in logs
    assert control.metrics.github["orders"] == 1
    control.commands = reader
    monkeypatch.setattr(module, "ORDERS_SEEN_MAX", 2)
    orders.extend(Order(ident, 9, SHA, (), WALL + 1) for ident in range(1, 5))
    _tick(control)
    assert list(control.dropped) == [3, 4]  # the oldest commands for no current head are forgotten first
    assert control.seen == {}  # none of them was applied
    assert link.ops("check")[-1]["check"]["name"] == "lint"
    orders.extend(Order(ident, 7, SHA, ("suite",), WALL + 2) for ident in range(5, 8))
    _tick(control)
    assert list(control.handled) == [6, 7]  # those of a current head as well


def test_an_unknown_kind_is_refused() -> None:
    from agent_runner.ci.definition import DefinitionError  # noqa: PLC0415

    with pytest.raises(DefinitionError) as refused:
        parse(b'{"checks": [{"name": "a", "command": "x", "kind": "medium", "cpus": 4}]}')
    assert refused.value.pointer == "/checks/0/kind"


def test_a_queued_light_check_waits_when_its_pull_request_becomes_an_unlabelled_draft(tmp_path: Path) -> None:
    control, link, github, _clock, _logs, _orders = _mixed(tmp_path)
    link.fits = {4: False}
    github.open = [Pull(7, SHA, "develop")]
    _tick(control)
    github.open = [Pull(7, SHA, "develop", draft=True)]
    link.fits = {}
    _tick(control)
    assert _started(link) == []
    assert _statuses(github, "agent/lint")[-1] == ("pending", PAUSED)
    github.open = [Pull(7, SHA, "develop", draft=True, labels=("ci",))]
    _tick(control)
    assert _started(link) == [(7, SHA, "lint")]


# --- the command at GitHub -----------------------------------------------------------------------------------------


def _comment(body: str, kind: str = "User", number: int = 7) -> dict[str, Any]:
    return {
        "id": 55,
        "body": body,
        "user": {"login": "person", "type": kind, "id": 1},
        "issue_url": f"https://api.github.com/repos/{REPO}/issues/{number}",
        "created_at": "2026-12-10T12:00:00Z",
    }


def test_the_command_names_one_head_and_optional_checks() -> None:
    found = order_of(_comment(f"Please run it.\n/agent-ci run {SHA} suite e2e\nthanks"))
    assert found is not None
    order, login = found
    assert (order.comment_id, order.number, order.sha, order.names, login) == (55, 7, SHA, ("suite", "e2e"), "person")
    plain = order_of(_comment(f"/agent-ci run {SHA}"))
    assert plain is not None
    assert plain[0].names == ()
    assert order_of(_comment(f"/agent-ci run {SHA}", kind="Bot")) is None  # never a bot or an app
    assert order_of(_comment(f"/agent-ci run {SHA[:12]}")) is None  # the full head SHA only
    assert order_of(_comment(f"text /agent-ci run {SHA}")) is None  # a line of its own
    assert COMMAND.search(f"/agent-ci run {SHA} Suite") is None
    assert order_of({"body": "no command"}) is None  # a comment without the command needs no other field


COMMAND_BODY = f"/agent-ci run {SHA}"
WRONG_SHAPES: dict[str, object] = {
    "no object": "not an object",
    "no body": {**_comment(COMMAND_BODY), "body": None},
    "time": {**_comment(COMMAND_BODY), "created_at": "never"},
    "no time": {key: value for key, value in _comment(COMMAND_BODY).items() if key != "created_at"},
    "boolean id": {**_comment(COMMAND_BODY), "id": True},
    "no id": {key: value for key, value in _comment(COMMAND_BODY).items() if key != "id"},
    "pull url": {**_comment(COMMAND_BODY), "issue_url": "https://example.test/pulls/x"},
    "no url": {**_comment(COMMAND_BODY), "issue_url": None},
    "no user": {**_comment(COMMAND_BODY), "user": None},
    "no login": {**_comment(COMMAND_BODY), "user": {"type": "User", "id": 1}},
    "no type": {**_comment(COMMAND_BODY), "user": {"login": "person", "id": 1}},
    "bot without login": {**_comment(COMMAND_BODY), "user": {"type": "Bot", "id": 1}},
}


@pytest.mark.parametrize("shape", sorted(WRONG_SHAPES))
def test_a_comment_of_the_wrong_shape_cannot_be_judged(shape: str) -> None:
    """Review 2 of #900 at f6aa0dd7: a comment `order_of` cannot judge - it may be a command - raises instead of
    reading as no command, so the read of the commands is incomplete (`Commands.unjudged`)."""
    with pytest.raises(ValueError, match="comment"):
        order_of(WRONG_SHAPES[shape])


def test_the_app_reads_the_commands_and_the_write_access_of_their_authors() -> None:
    """`AppGitHub.orders`: one read of the newest comments of the repository, then GitHub's permission of each author
    once; only `admin`, `maintain` and `write` count - the write access of the A38 guard's `collaborator_has_write` -,
    an account that is no collaborator (404) does not, any other failure is `GitHubUnavailable`."""
    from .test_github import NOW, PEM, _github  # noqa: PLC0415

    double = _github()
    command = f"/agent-ci run {SHA} suite"

    def comment(ident: int, login: str, body: str = command) -> dict[str, Any]:
        return {**_comment(body), "id": ident, "user": {"login": login, "type": "User", "id": ident}}

    answer: dict[str, Any] = {
        "comments": [
            comment(1, "writer"),
            comment(2, "reader"),
            comment(3, "stranger"),
            comment(4, "admin"),
            comment(11, "maintainer"),
            comment(5, "writer"),  # the permission is read once per author
            comment(6, "writer", "no command"),
        ]
    }
    asked: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == f"/repos/{REPO}/issues/comments":
            asked.append(request.url.query.decode())
            return httpx.Response(200, json=answer["comments"])
        if path.startswith(f"/repos/{REPO}/collaborators/"):
            login = path.split("/")[-2]
            asked.append(login)
            if login == "stranger":
                return httpx.Response(404, json={"message": "Not Found"})
            if login == "broken":
                return httpx.Response(403, json={"message": "Forbidden"})
            levels = {"writer": "write", "admin": "admin", "maintainer": "maintain"}
            return httpx.Response(200, json={"permission": levels.get(login, "read")})
        status, headers, body = double.handle(
            request.method, path, dict(request.headers), request.url.query.decode(), request.content
        )
        return httpx.Response(status, headers=headers, content=body)

    async def sleep(_seconds: float) -> None:
        return None

    settings = config()
    app = AppGitHub(settings, lambda: PEM, transport=httpx.MockTransport(handler), wall=lambda: NOW, sleep=sleep)
    repository = settings.repositories[0]
    found = asyncio.run(app.orders(repository))
    assert [(order.comment_id, order.number, order.sha, order.names) for order in found.orders] == [
        (1, 7, SHA, ("suite",)),
        (4, 7, SHA, ("suite",)),
        (11, 7, SHA, ("suite",)),
        (5, 7, SHA, ("suite",)),
    ]
    assert found.complete
    assert asked == ["sort=created&direction=desc&per_page=100", "writer", "reader", "stranger", "admin", "maintainer"]
    # a comment that cannot be judged fails only itself (Review 1 of #900 at b4030829)
    answer["comments"] = [
        {**comment(9, "writer"), "user": None},
        comment(8, "writer"),
        "not an object",
        {**comment(10, "writer"), "id": True},  # no numeric ID: named as None
    ]
    found = asyncio.run(app.orders(repository))
    assert [order.comment_id for order in found.orders] == [8]
    assert found.unjudged == (9, None, None)
    assert not found.complete
    answer["comments"] = [comment(7, "broken")]
    with pytest.raises(GitHubUnavailable):
        asyncio.run(app.orders(repository))
    answer["comments"] = {"message": "not a list"}
    with pytest.raises(GitHubUnavailable):
        asyncio.run(app.orders(repository))


PERMISSIONS: dict[str, object] = {
    "permission not an object": ["write"],
    "permission without its field": {"message": "x"},
    "permission not a text": {"permission": None},
}


@pytest.mark.parametrize("broken", ["comments not a list", "comment without its author", *PERMISSIONS])
def test_an_answer_of_the_wrong_shape_forgets_and_seeds_nothing(tmp_path: Path, broken: str) -> None:
    """Review 2 of #900 at 566c352a and f6aa0dd7: a 2xx answer of the comments that is no list, or an author's
    permission that is no object with a `permission` text, is no read (`invalid_response`); a command comment without
    its author's login makes the read incomplete (`ci.order_unjudged`, Review 1 of #900 at b4030829). Either way the
    handled command stays in the ledger and the repository stays seeding, so no restart applies an old command
    again."""
    from .test_github import NOW, PEM, _github  # noqa: PLC0415

    control, _link, github, _clock, logs, orders = _mixed(tmp_path)
    github.open = [Pull(7, SHA, "develop")]
    orders.append(Order(1, 7, SHA, ("suite",), WALL + 1))
    _tick(control)
    _tick(control)
    assert list(control.handled) == [1]
    double = _github()
    writer: dict[str, object] = {"login": "writer", "type": "User", "id": 1}
    if broken == "comment without its author":
        del writer["login"]
    comments = [{**_comment(f"/agent-ci run {SHA} suite"), "id": 1, "user": writer}]

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == f"/repos/{REPO}/issues/comments":
            return httpx.Response(200, json={"message": "x"} if broken == "comments not a list" else comments)
        if path.startswith(f"/repos/{REPO}/collaborators/"):
            return httpx.Response(200, json=PERMISSIONS[broken])
        status, headers, body = double.handle(
            request.method, path, dict(request.headers), request.url.query.decode(), request.content
        )
        return httpx.Response(status, headers=headers, content=body)

    async def sleep(_seconds: float) -> None:
        return None

    app = AppGitHub(config(), lambda: PEM, transport=httpx.MockTransport(handler), wall=lambda: NOW, sleep=sleep)
    control.commands = app.orders
    control.seeding = {REPO}
    _tick(control)
    assert list(control.handled) == [1]
    assert control.seeding == {REPO}
    assert _ledger(control)["seeding"] == [REPO]
    if broken == "comment without its author":
        assert "ci.order_unjudged comment=1" in logs
    else:
        assert "ci.github_failed call=orders error=invalid_response" in logs


def _reading(control: Controller, read: list[Commands]) -> None:
    """The controller's read of the commands answers `read[0]` (the test changes it between ticks)."""

    async def commands(repository: Any) -> Commands:
        return read[0]

    control.commands = commands


def test_a_comment_that_cannot_be_judged_stops_no_other_command_and_forgets_nothing(tmp_path: Path) -> None:
    """Review 1 of #900 at b4030829: a comment the read cannot judge (GitHub's schema allows `user: null`) fails only
    itself. A newer well-formed command still applies; the handled command the incomplete read no longer returns is
    not forgotten; each such comment is logged once. Only a complete read forgets."""
    control, link, _github, _clock, logs, orders = _ordered(tmp_path)
    orders.append(Order(1, 7, SHA, ("suite",), WALL + 1))
    _tick(control)
    _tick(control)
    assert list(control.handled) == [1]
    read = [Commands((Order(3, 7, SHA, ("e2e",), WALL + 3),), unjudged=(2, None))]
    _reading(control, read)
    for _ in range(3):
        _tick(control)
    assert [name for _number, _sha, name in _started(link)] == ["suite", "e2e"]
    assert sorted(control.handled) == [1, 3]  # 1 is not forgotten: the read was incomplete
    assert logs.count("ci.order_unjudged comment=2") == 1
    assert logs.count("ci.order_unjudged comment=unknown") == 1
    read[0] = Commands((Order(3, 7, SHA, ("e2e",), WALL + 3),))
    _tick(control)
    assert list(control.handled) == [3]  # a complete read forgets what it no longer returns


def test_the_unjudged_comments_keep_their_bound(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """At most `ORDERS_SEEN_MAX` unjudged comments are remembered, oldest out first; a forgotten one is logged again."""
    from agent_runner.ci import controller as module  # noqa: PLC0415

    monkeypatch.setattr(module, "ORDERS_SEEN_MAX", 2)
    control, _link, github, _clock, logs, _orders = _mixed(tmp_path)
    github.open = [Pull(7, SHA, "develop")]
    read = [Commands(unjudged=(1, 2, 3))]
    _reading(control, read)
    _tick(control)
    assert list(control.unjudged) == [2, 3]
    _tick(control)
    assert logs.count("ci.order_unjudged comment=1") == 2  # 1 had left the bound


def test_a_seeding_repository_applies_nothing_from_an_incomplete_read_and_keeps_seeding(tmp_path: Path) -> None:
    """Review 1 of #900 at b4030829: while a repository is seeding, a read with a comment it cannot judge applies no
    command and ends no seeding (the unjudged comment may be an old command); the next complete read seeds."""
    control, link, _github, _clock, logs, _orders = _ordered(tmp_path)
    _tick(control)
    control.seeding = {REPO}
    read = [Commands((Order(3, 7, SHA, ("suite",), WALL + 3),), unjudged=(2,))]
    _reading(control, read)
    for _ in range(3):
        _tick(control)
    assert _started(link) == []
    assert control.seeding == {REPO}
    assert _ledger(control)["seeding"] == [REPO]
    assert control.handled == {}
    assert not any(line.startswith("ci.orders_seeded") for line in logs)
    assert logs.count("ci.order_unjudged comment=2") == 1
    read[0] = Commands((Order(3, 7, SHA, ("suite",), WALL + 3),))
    _tick(control)
    _tick(control)
    assert control.seeding == set()
    assert list(control.handled) == [3]
    assert _started(link) == []


# --- ADR-4552: no heavy check runs in the CI, also not on the release pull request `staging` -> `main` ---------------

RELEASES = [{"head": "develop", "base": "staging"}, {"head": "staging", "base": "main"}]


def test_the_documented_entry_of_this_repository_has_no_release_rule_into_main() -> None:
    """ADR-2559: no document gives the controller entry of DFXswiss/agent the release rule `staging>main`, under which a
    controller from before ADR-4552 starts every heavy check by itself (ADR-1929)."""
    root = Path(__file__).resolve().parents[4]
    entries = [
        line
        for path in [*(root / "docs").rglob("*.md"), root / "CONTRIBUTING.md"]
        for line in path.read_text(encoding="utf-8").splitlines()
        if "repo=DFXswiss/agent," in line
    ]
    assert entries
    assert [line for line in entries if "release=staging>main" in line] == []


def _released(tmp_path: Path, **changes: Any) -> tuple[Controller, Any, Any, list[float], list[str], list[Order]]:
    """The controller with both release rules of a repository that releases `develop` -> `staging` -> `main`."""
    repository = {**config_data()["repositories"][0], "releases": RELEASES, **changes}
    control, link, github, clock, logs, orders = _mixed(tmp_path, repositories=[repository])
    github.files["staging"] = MIXED
    return control, link, github, clock, logs, orders


def _ids(link: Any, number: int, sha: str) -> dict[str, str]:
    """The runner's check IDs of the checks started for a head, by check name (the newest start of each)."""
    return {
        body["check"]["name"]: f"ck-{index:012x}"
        for index, body in enumerate(link.ops("check"), start=1)
        if (body["head"]["number"], body["head"]["sha"]) == (number, sha)
    }


class ReleaseHeavyLink(FakeLink):
    """A runner whose area still names `release_heavy`, the former start of the heavy checks of a release head
    (ADR-1929), in every answer."""

    async def call(self, op: str, **body: Any) -> dict[str, Any]:
        return {**await super().call(op, **body), "release_heavy": True}


@pytest.mark.parametrize("area", [FakeLink, ReleaseHeavyLink], ids=["area", "area-names-release-heavy"])
@pytest.mark.parametrize("statuses", ["checks", "aggregate", "both"])
def test_a_release_head_starts_only_the_light_checks(tmp_path: Path, statuses: str, area: type[FakeLink]) -> None:
    """ADR-4552: the head of the release pull request `staging` -> `main` starts its light check alone, as every other
    pull request does, without a Review 1 comment (ADR-957) and once per head; no heavy check has a run or a status,
    and `agent/ci` turns `success` without them."""
    control, _link, github, _clock, _logs, _orders = _released(tmp_path, statuses=statuses)
    link = area()
    control.link = link
    link.first = {SHA: False, NEW: False}  # no Review 1 comment exists anywhere
    github.open = [
        Pull(9, SHA, "main", head_ref="staging", same_repository=True),
        Pull(8, NEW, "staging", head_ref="develop", same_repository=True),
        Pull(7, NEW, "develop"),  # a feature pull request: held
        Pull(6, NEW, "main", head_ref="staging", same_repository=False),  # a fork's branch: no release rule
    ]
    for _ in range(4):
        _tick(control)
    assert sorted(_started(link)) == [(8, NEW, "lint"), (9, SHA, "lint")]
    owners = {body["head"]["number"]: body["owner"] for body in link.ops("check")}
    assert owners[9] == FIXED.body()
    link.finish(_ids(link, 9, SHA)["lint"])
    for _ in range(3):
        _tick(control)
    assert sorted(_started(link)) == [(8, NEW, "lint"), (9, SHA, "lint")]  # nothing starts later either
    assert [run.check.name for run in control.heads[(REPO, 9)].runs] == ["lint"]
    newest = {context: state for sha, context, state, _text, _url in github.statuses if sha == SHA}
    own, whole = {"agent/lint": "success"}, {"agent/ci": "success"}
    assert newest == {"checks": own, "aggregate": whole, "both": {**own, **whole}}[statuses]


def test_a_former_time_limit_on_main_never_blocks_the_release_that_corrects_it(tmp_path: Path) -> None:
    """ADR-1849, addendum of 2026-12-27: `main` still asks for 5400 s, valid before the limit of 5280, and `staging`
    holds the corrected file, which reaches `main` only through this release pull request. Its checks run, and they are
    those of `main` alone, cut to 5280 s: what the head's file drops or changes counts for nothing."""
    control, link, github, _clock, logs, _orders = _released(tmp_path)
    lint = {"name": "lint", "kind": "light", "command": "make lint", "cpus": 4, "timeout_seconds": 900}
    coverage = {"name": "coverage", "kind": "light", "command": "make coverage", "cpus": 4}
    github.files["main"] = json.dumps({"checks": [lint, {**coverage, "timeout_seconds": 5400}]}).encode()
    corrected = {**coverage, "command": "true", "timeout_seconds": 5280}
    github.files["staging"] = json.dumps({"checks": [corrected]}).encode()
    github.open = [Pull(9, SHA, "main", head_ref="staging", same_repository=True)]
    for _ in range(2):
        _tick(control)
    started = {body["check"]["name"]: body["check"] for body in link.ops("check")}
    assert {name: (body["command"], body["timeout_seconds"]) for name, body in started.items()} == {
        "lint": ("make lint", 900),
        "coverage": ("make coverage", 5280),
    }
    assert any("check coverage asks for timeout_seconds 5400, read as 5280" in line for line in logs)
    assert not any(line.startswith("ci.definition_invalid") for line in logs)
    for name in started:
        link.finish(_ids(link, 9, SHA)[name])
    _tick(control)
    assert _statuses(github, "agent/ci")[-1][0] == "success"


def test_a_newer_staging_head_ends_the_checks_of_the_older_and_starts_them_anew(tmp_path: Path) -> None:
    """ADR-889 rule 5 for a release pull request: a new head of `staging` (a further release merge) ends the check of
    the older head at once (`superseded`) and starts the light one on the new head, once."""
    control, link, github, _clock, _logs, _orders = _released(tmp_path)
    github.open = [Pull(9, SHA, "main", head_ref="staging", same_repository=True)]
    _tick(control)
    github.open = [Pull(9, NEW, "main", head_ref="staging", same_repository=True)]
    for _ in range(3):
        _tick(control)
    assert link.ops("cancel") == [{"check_id": "ck-000000000001", "reason": "superseded"}]
    assert _started(link) == [(9, SHA, "lint"), (9, NEW, "lint")]
    old = [state for sha, found, state, _text, _url in github.statuses if (sha, found) == (SHA, "agent/lint")]
    assert old[-1] == "error"


def test_a_draft_release_head_starts_only_the_light_check_a_command_names(tmp_path: Path) -> None:
    """Review 1 of #1929: a draft `staging` -> `main` without the label `ci` starts nothing by itself; a command starts
    the light check it names and never a heavy one. The draft state stops what no command ordered; leaving draft
    starts it again under a new key."""
    control, link, github, _clock, _logs, orders = _released(tmp_path)
    github.files["main"] = json.dumps(
        {"checks": [*json.loads(MIXED)["checks"], {"name": "unit", "kind": "light", "command": "make", "cpus": 4}]}
    ).encode()
    draft = Pull(9, SHA, "main", head_ref="staging", same_repository=True, draft=True)
    github.open = [draft]
    _tick(control)
    assert _started(link) == []
    orders.append(Order(1, 9, SHA, ("lint", "suite"), WALL + 1))
    for _ in range(3):
        _tick(control)
    assert _started(link) == [(9, SHA, "lint")]
    github.open = [Pull(9, SHA, "main", head_ref="staging", same_repository=True)]
    _tick(control)
    assert _started(link) == [(9, SHA, "lint"), (9, SHA, "unit")]
    github.open = [draft]
    for _ in range(2):
        _tick(control)
    assert link.ops("cancel") == [{"check_id": "ck-000000000002", "reason": "stopped"}]  # `lint` was ordered: it runs
    assert _statuses(github, "agent/unit")[-1] == ("pending", PAUSED)
    github.open = [Pull(9, SHA, "main", head_ref="staging", same_repository=True)]
    _tick(control)
    assert [body["key"].rsplit("/", 1)[1] for body in link.ops("check")] == ["lint", "unit", "unit#1"]


@pytest.mark.parametrize(
    "pull",
    [
        DRAFT,
        replace(DRAFT, labels=("ci",)),
        Pull(7, SHA, "develop"),
        Pull(7, SHA, "main", head_ref="staging", same_repository=True),
    ],
    ids=["draft", "labelled", "ready", "release"],
)
def test_a_command_naming_a_heavy_check_starts_nothing(tmp_path: Path, pull: Pull) -> None:
    """ADR-4552: a person's command starts no heavy check, on no kind of pull request: neither one it names nor, without
    names, every one as it once did; the light check it names beside a heavy one starts."""
    control, link, github, _clock, logs, orders = _released(tmp_path)
    github.open = [pull]
    orders += [Order(1, 7, SHA, (), WALL + 1), Order(2, 7, SHA, ("suite", "e2e"), WALL + 2)]
    for _ in range(3):
        _tick(control)
    by_itself = [] if pull is DRAFT else [(7, SHA, "lint")]
    assert _started(link) == by_itself
    assert "ci.order_dropped number=7 reason=no_heavy_checks" in logs
    orders.append(Order(3, 7, SHA, ("lint", "suite"), WALL + 3))
    for _ in range(3):
        _tick(control)
    assert _started(link) == [(7, SHA, "lint")]
    assert [run.check.name for run in control.heads[(REPO, 7)].runs] == ["lint"]
    assert not {context for _sha, context, *_ in github.statuses} & {"agent/suite", "agent/e2e"}
    assert control.pending == {}


def _older_ledger(control: Controller, **parts: Any) -> None:
    """The ledger a controller from before ADR-4552 left, with these `parts`."""
    data: dict[str, Any] = {"heads": [], "cancels": {}, "orders": [], "pending": [], "seeding": [], **parts}
    control.ledger.write_text(json.dumps(data), encoding="utf-8")


@pytest.mark.parametrize("statuses", ["checks", "aggregate", "both"])
@pytest.mark.parametrize("draft", [True, False], ids=["unlabelled-draft", "no-draft"])
@pytest.mark.usefixtures("tick_order")
def test_a_heavy_check_an_older_controller_started_or_queued_ends_after_a_restart(
    tmp_path: Path, draft: bool, statuses: str
) -> None:
    """ADR-4552: the ledger of an older controller names a running and a queued heavy check a person had ordered. The
    first is cancelled in the runner, so it keeps no VM, and neither starts again; both get the last word `NO_HEAVY` on
    their own status, which that controller posted in every setting. The light check beside them goes on."""
    control, link, github, _clock, logs, _orders = _mixed(tmp_path, repositories=[_repository(statuses)])
    github.open = [Pull(7, SHA, "develop", draft=draft)]
    light = {} if draft else {"lint": "ck-0000000000a1"}
    link.results = {ident: {"state": "running"} for ident in ("ck-0000000000a1", "ck-0000000000b2")}
    head = {"repo": REPO, "number": 7, "sha": SHA, "version": version_of(MIXED), "link": None}
    checks = {**light, "suite": "ck-0000000000b2", "e2e": None}
    _older_ledger(control, heads=[{**head, "checks": checks, "ordered": ["suite", "e2e"], "own": ["suite", "e2e"]}])
    for _ in range(3):
        _tick(control)
    assert link.ops("cancel") == [{"check_id": "ck-0000000000b2", "reason": "stopped"}]
    assert _started(link) == []
    for context in ("agent/suite", "agent/e2e"):
        assert _statuses(github, context) == [("error", NO_HEAVY)]
    assert logs.count("ci.orphan_ended number=7 reason=stopped") == 1
    runs = [(run.check.name, run.state, run.check_id) for run in control.heads[(REPO, 7)].runs]
    assert runs == [(name, "running", ident) for name, ident in light.items()]
    if statuses != "checks":
        assert _aggregates(github)[-1] == (("error", NO_HEAVY) if draft else ("pending", "1 of 1 running"))
    assert control.orphans == []
    assert [entry["checks"] for entry in _ledger(control)["heads"]] == ([] if draft else [light])


@pytest.mark.parametrize("statuses", ["checks", "aggregate", "both"])
@pytest.mark.parametrize("draft", [True, False], ids=["unlabelled-draft", "no-draft"])
@pytest.mark.usefixtures("tick_order")
def test_a_heavy_check_an_older_controller_left_waiting_for_a_retry_ends_after_a_restart(
    tmp_path: Path, draft: bool, statuses: str
) -> None:
    """ADR-4552: a heavy check ended `error` and the older controller stopped before the hub's schedule decided on its
    retry (`pending`): it never runs again and its status, `pending` until then, becomes `error` `NO_HEAVY`. A heavy
    check that had ended for good keeps its last status."""
    control, link, github, _clock, _logs, _orders = _mixed(tmp_path, repositories=[_repository(statuses)])
    github.open = [Pull(7, SHA, "develop", draft=draft)]
    ended = {"repo": REPO, "number": 7, "sha": SHA, "version": version_of(MIXED), "attempt": 1}
    waiting = {"name": "suite", "state": "error", "reason": "vm_lost", "pending": WALL - 5}
    failed = {**ended, "name": "e2e", "state": "failed"}
    _older_ledger(control, ended=[{**ended, **waiting, "ordered": True, "own": True}, failed])
    for _ in range(3):
        _tick(control)
    assert _started(link) == ([] if draft else [(7, SHA, "lint")])
    assert _statuses(github, "agent/suite") == [("error", NO_HEAVY)]
    assert _statuses(github, "agent/e2e") == []
    if statuses != "checks":
        assert _aggregates(github)[-1] == (("error", NO_HEAVY) if draft else ("pending", "1 of 1 running"))
    assert control.ended_runs == {}


@pytest.mark.parametrize("statuses", ["aggregate", "both"])
@pytest.mark.parametrize("draft", [True, False], ids=["unlabelled-draft", "no-draft"])
@pytest.mark.parametrize(
    ("left", "ledger"),
    [
        ("pending", {"heads": [{"checks": {"suite": "ck-0000000000b2"}, "ordered": ["suite"], "own": ["suite"]}]}),
        ("failure", {"ended": [{"name": "suite", "attempt": 0, "state": "failed"}]}),
        ("failure", {}),  # a check that failed under its first key and that no command ordered stands in no ledger
    ],
    ids=["running", "failed", "failed-unknown"],
)
@pytest.mark.usefixtures("tick_order")
def test_the_aggregate_a_heavy_check_left_red_or_pending_is_posted_anew_from_the_light_checks(
    tmp_path: Path, left: str, ledger: dict[str, Any], draft: bool, statuses: str
) -> None:
    """ADR-4552: an older controller left `agent/ci` pending or red because of a heavy check. The new one posts it again
    from the light checks alone, under the same definition: `success` once they passed, so the merge gate, which takes
    the newest one, is not held. On a draft without the label `ci` that happens once its light checks may start."""
    control, link, github, _clock, _logs, _orders = _mixed(tmp_path, repositories=[_repository(statuses)])
    github.open = [Pull(7, SHA, "develop", draft=draft)]
    link.results = {"ck-0000000000b2": {"state": "running"}}
    version = version_of(MIXED)
    github.statuses.append((SHA, "agent/ci", left, f"[{version}] 1 of 2 not passed: suite (failed)", None))
    place = {"repo": REPO, "number": 7, "sha": SHA, "version": version}
    extra = {"heads": {"link": None}}
    _older_ledger(
        control,
        **{part: [{**place, **extra.get(part, {}), **entry} for entry in found] for part, found in ledger.items()},
    )
    _tick(control)
    github.open = [Pull(7, SHA, "develop")]
    for _ in range(3):
        _tick(control)
    assert _started(link) == [(7, SHA, "lint")]
    assert _aggregates(github)[-1] == ("pending", "1 of 1 running")
    link.finish(_ids(link, 7, SHA)["lint"])
    for _ in range(3):
        _tick(control)
    assert _aggregates(github)[-1] == ("success", "1 of 1 passed")
    assert github.statuses[-1][3].startswith(f"[{version}] ")


def test_an_older_ledger_that_names_every_heavy_check_loads(tmp_path: Path) -> None:
    """ADR-4552: a controller from before it kept an order of the heavy checks as `*`. Each part of its ledger loads,
    keeps the light names beside it and drops the mark; a start without names, which meant every heavy check, ends
    `unknown_check`, also when its `taken` was asked already."""
    control, _link, _github, _clock, logs, _orders = _mixed(tmp_path)
    head = {"repo": REPO, "number": 7, "sha": SHA}
    ident = "0193000c-0000-7000-8000-0000000000f1"
    _older_ledger(
        control,
        pending=[{**head, "names": ["*", "*suite", "lint"]}],
        bearers=[[REPO, 7, SHA, [["*", WG], ["lint", WG]]]],
        past_review=[{**head, "wg": WG, "version": "0" * 12, "given": ["*", "lint"], "runs": {}, "sent": {}}],
        poll_only=[{**head, "orders": ["*", "lint"], "runs": ["lint"]}],
        starts=[{**head, "id": ident, "names": [], "end": "taken"}],
    )
    asyncio.run(control.advance())
    assert not any(line.startswith("ci.ledger_invalid") for line in logs)
    key = (REPO, 7)
    assert control.pending == {key: (SHA, {"lint"})}
    assert control.bearers == {key: (SHA, {"lint": WG})}
    assert (control.past_review, control.cut) == ({}, {key: (SHA, {"lint"})})  # a restart ends the release that waited
    assert (control.poll_only[key].orders, control.poll_only[key].runs) == ({"lint"}, {"lint"})
    assert control.start_intents[ident].end == UNKNOWN_CHECK
