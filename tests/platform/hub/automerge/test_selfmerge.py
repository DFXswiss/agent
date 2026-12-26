"""U-HUB-automerge (KONZEPT E-60, supplement of 2026-12-24; switch `hub_self_merge`, `agent_hub.automerge.selfmerge`):
the hub merges every finished pull request by itself - a head in no class too, and a finished draft nobody works on is
taken out of draft first -, and everything that holds a merge back still does.

Red on the old state: a head in no class waited `not_eligible` for a person, and a finished draft waited for a device's
report."""

from __future__ import annotations

from collections.abc import Iterator
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import pytest

from agent_hub.automerge import conditions, hubdecide, selfmerge, store
from agent_hub.features import HUB_SELF_MERGE, Switches
from agent_hub.merging import policy
from agent_hub.merging import requests as merge_requests
from agent_hub.operations import readying
from agent_hub.sessions import prompts
from tests.platform.hub.automerge.support import NUMBER, merge_rule
from tests.platform.hub.automerge.test_decision import NEW_HEAD, facts, ready, setting
from tests.platform.hub.automerge.test_executor_handover import core_repo, request_of
from tests.platform.hub.automerge.test_hubdecide import finished, hub_pass, hub_rows, requests, state_of
from tests.platform.hub.automerge.test_hubfacts_lifecycle import BUILT, built
from tests.platform.hub.contexts.support import Checkpoints

UNCLASSED = {"change_class": "none"}


@pytest.fixture(autouse=True)
def fresh_memory() -> Iterator[None]:
    hubdecide.TRIED.clear()
    before = selfmerge._BOUND[0]
    yield
    selfmerge._BOUND[0] = before
    hubdecide.TRIED.clear()
    policy.set_hand_over(False)
    policy.configure()


@pytest.fixture
def recorded(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The heads whose Ready the hub recorded (`readying.ordered`, whose own rules `test_ready.py` proves)."""
    heads: list[str] = []

    def ordered(_connection: Any, _repo: Any, _number: int, head: str, **_options: Any) -> str:
        heads.append(head)
        return readying.RECORDED

    monkeypatch.setattr(readying, "ordered", ordered)
    return heads


AGENT = "dfxswiss/agent"
"""The repository whose Review 2 follows a merge into `develop` by the organization's setting (`switched`)."""
OTHER = "dfxswiss/api"


def switched(
    checkpoints: Checkpoints, found: dict[str, Any], *, task: str = "idle", on: bool = True, repo: str = OTHER
) -> None:
    """A link whose pull request in `repo` is finished with the facts `found`, its task in the state `task`, the switch
    `on`; the setting names Review 1 for `AGENT` alone."""
    ready(checkpoints)
    core_repo(checkpoints, repo)
    finished(checkpoints, found)
    desk = checkpoints.outbox.desk
    merge_rule(desk, AGENT)
    desk.execute("UPDATE hub.core_pull SET draft = %s WHERE number = %s", bool(found["draft"]), NUMBER)
    worked(checkpoints, task)
    selfmerge._BOUND[0] = on


def worked(checkpoints: Checkpoints, state: str) -> None:
    checkpoints.outbox.desk.execute(
        "UPDATE hub.task SET state = %s WHERE id IN (SELECT task_id FROM hub.core_pull_task WHERE number = %s)",
        state,
        NUMBER,
    )


def pull_of(checkpoints: Checkpoints) -> tuple[UUID, int]:
    [(repo,)] = checkpoints.outbox.desk.rows("SELECT repo_id::text FROM hub.core_pull WHERE number = %s", NUMBER)
    return UUID(repo), NUMBER


def test_the_switch_is_bound_from_the_hubs_features() -> None:
    selfmerge.bind(Switches("dev", frozenset({HUB_SELF_MERGE})))
    assert selfmerge.on()
    selfmerge.bind(Switches("prd"))
    assert not selfmerge.on()


def test_the_working_roles_are_those_of_a_merge_request() -> None:
    assert selfmerge.OWNING_ROLES == merge_requests.OWNING_ROLES


def test_the_class_is_the_only_condition_the_switch_lifts() -> None:
    names = [name for name, _test in conditions.CHECKS]
    lifted = conditions.Conditions(self_merge=True)
    unclassed = SimpleNamespace(change_class="none")
    assert "not_eligible" in names
    assert not conditions._unclassed(unclassed, lifted)  # type: ignore[arg-type]
    assert conditions._unclassed(unclassed, conditions.Conditions())  # type: ignore[arg-type]


@pytest.mark.parametrize(("on", "handed"), [(True, 1), (False, 0)])
def test_a_head_in_no_class_is_merged_only_while_the_switch_is_on(
    checkpoints: Checkpoints, on: bool, handed: int
) -> None:
    switched(checkpoints, facts(**UNCLASSED), on=on)
    assert hub_pass(checkpoints) == handed
    assert requests(checkpoints) == handed
    if on:
        assert request_of(checkpoints)[1] == "auto_merge"
        assert hub_rows(checkpoints) == [("ordered", "hub", None, None)]


@pytest.mark.parametrize("held", ["off", "frozen", "conflict", "review2", "checks", "changes_requested"])
def test_everything_else_still_holds_a_merge_back(checkpoints: Checkpoints, held: str) -> None:
    changes: dict[str, dict[str, Any]] = {
        "conflict": {"mergeable": False},
        "review2": {"review2": "defects"},
        "checks": {"checks": "failure"},
        "changes_requested": {"changes_requested": True},
    }
    switched(checkpoints, facts(**UNCLASSED, **changes.get(held, {})))
    desk = checkpoints.outbox.desk
    if held == "off":
        assert setting(checkpoints, "off")[0] == 200
    elif held == "frozen":
        desk.execute(
            "INSERT INTO hub.merge_freeze (org_id, frozen, set_by, set_at) VALUES (%s, true, %s, now())"
            " ON CONFLICT (org_id) DO UPDATE SET frozen = true",
            desk.org,
            checkpoints.scene.admin.id,
        )
    assert hub_pass(checkpoints) == 0
    assert requests(checkpoints) == 0


def test_a_finished_draft_nobody_works_on_is_taken_out_of_draft(checkpoints: Checkpoints, recorded: list[str]) -> None:
    """The hub's own pass records the Ready and keeps it; the merge follows once the pull request is no draft."""
    switched(checkpoints, facts(**UNCLASSED, draft=True))
    assert hub_pass(checkpoints) == 0  # a Ready is no hand-over
    assert len(recorded) == 1
    assert state_of(checkpoints)[4] is not None  # the head is marked readied
    assert store.READIED in [row[0] for row in hub_rows(checkpoints)]
    assert requests(checkpoints) == 0
    # the same head is readied once
    hubdecide.TRIED.clear()
    assert hub_pass(checkpoints) == 0
    assert len(recorded) == 1
    # the reader sees it out of draft: the merge is handed over at once
    hubdecide.TRIED.clear()
    finished(checkpoints, facts(**UNCLASSED))
    checkpoints.outbox.desk.execute("UPDATE hub.core_pull SET draft = false WHERE number = %s", NUMBER)
    assert hub_pass(checkpoints) == 1


@pytest.mark.parametrize(
    ("ended", "attempts", "again"),
    [("failed", 1, True), ("stale", 2, True), ("failed", readying.MAX_ATTEMPTS, False), (None, 1, False)],
)
def test_a_ready_that_ended_without_the_write_is_tried_again_without_a_device(
    checkpoints: Checkpoints,
    recorded: list[str],
    monkeypatch: pytest.MonkeyPatch,
    *,
    ended: str | None,
    attempts: int,
    again: bool,
) -> None:
    """The hub's own pass wants the Ready again up to the bound and keeps it, with the code of the attempt before in
    the audit; one that still waits is left alone (red on the old state: every pass rolled its decision back, so the
    draft of a task without a reporting device stayed a draft)."""
    switched(checkpoints, facts(**UNCLASSED, draft=True))
    hub_pass(checkpoints)
    assert len(recorded) == 1
    before = state_of(checkpoints)[4]
    monkeypatch.setattr(readying, "failed", lambda *_args, **_options: ended)
    monkeypatch.setattr(readying, "attempts", lambda *_args, **_options: attempts)
    hubdecide.TRIED.clear()
    hub_pass(checkpoints)
    assert len(recorded) == (2 if again else 1)
    assert state_of(checkpoints)[4] == before  # still marked: the next look finds the new attempt
    events = checkpoints.outbox.desk.rows(
        "SELECT detail ->> 'code' FROM hub.audit WHERE action = %s AND detail ->> 'event' = %s ORDER BY seq",
        store.AUDIT,
        store.READIED,
    )
    code = {"stale": "merge_outdated"}.get(str(ended), "upstream_error")
    assert events == ([(None,), (code,)] if again else [(None,)])


def test_a_failed_ready_is_tried_again_only_while_the_head_still_wants_it(
    checkpoints: Checkpoints, recorded: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A condition of Ready that went missing after the first attempt (changes requested) stops the second one until
    it holds again (red on the old state: the retry asked for the Ready whatever the facts said)."""
    switched(checkpoints, facts(**UNCLASSED, draft=True))
    hub_pass(checkpoints)
    assert len(recorded) == 1
    before = state_of(checkpoints)[4]
    monkeypatch.setattr(readying, "failed", lambda *_args, **_options: "failed")
    monkeypatch.setattr(readying, "attempts", lambda *_args, **_options: 1)
    finished(checkpoints, facts(**UNCLASSED, draft=True, changes_requested=True))
    hubdecide.TRIED.clear()
    assert hub_pass(checkpoints) == 0
    assert hubdecide.TRIED != {}  # decided, and rolled back
    assert len(recorded) == 1
    assert state_of(checkpoints)[4] == before  # still marked: a later pass looks again
    finished(checkpoints, facts(**UNCLASSED, draft=True))
    hubdecide.TRIED.clear()
    hub_pass(checkpoints)
    assert len(recorded) == 2


@pytest.mark.parametrize("state", selfmerge.BUSY)
def test_a_draft_somebody_works_on_stays_a_draft(checkpoints: Checkpoints, recorded: list[str], state: str) -> None:
    """Both reviews are recorded, but a session of the task still works: the pull request is not finished. Once the
    session rests, the next pass takes it out of draft."""
    switched(checkpoints, facts(**UNCLASSED, draft=True), task=state)
    assert hub_pass(checkpoints) == 0
    assert recorded == []
    assert hubdecide.TRIED == {}  # not even a candidate: nothing delays it once the work ends
    worked(checkpoints, "idle")
    hub_pass(checkpoints)
    assert len(recorded) == 1


def test_a_prompt_not_delivered_yet_is_open_work(
    checkpoints: Checkpoints, recorded: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    switched(checkpoints, facts(**UNCLASSED, draft=True))
    waiting = {"any": SimpleNamespace(pending=("prompt",))}
    monkeypatch.setattr(prompts, "routing_of", lambda _connection, _sessions: waiting)
    repo, number = pull_of(checkpoints)
    with checkpoints.outbox.desk.hub.pool.connection() as connection:
        assert selfmerge.worked_on(connection, repo, number)
    assert hub_pass(checkpoints) == 0
    assert recorded == []
    assert state_of(checkpoints)[4] is None  # nothing readied: wanted again later
    waiting["any"] = SimpleNamespace(pending=())
    with checkpoints.outbox.desk.hub.pool.connection() as connection:
        assert not selfmerge.worked_on(connection, repo, number)


def test_a_persons_draft_hold_stands(checkpoints: Checkpoints, recorded: list[str]) -> None:
    switched(checkpoints, facts(**UNCLASSED, draft=True, draft_hold="held"))
    assert hub_pass(checkpoints) == 0
    assert recorded == []


def test_a_new_commit_starts_the_conditions_anew(checkpoints: Checkpoints, recorded: list[str]) -> None:
    """The reviews name one head: after a new commit the reader's row shows none of them, so nothing is decided."""
    switched(checkpoints, facts(**UNCLASSED, draft=True))
    finished(checkpoints, facts(**UNCLASSED, draft=True, head_key=NEW_HEAD, review1="missing", review2="missing"))
    checkpoints.outbox.desk.execute(
        "UPDATE hub.core_pull SET review1_on_head = false, review2_on_head = false WHERE number = %s", NUMBER
    )
    assert hub_pass(checkpoints) == 0
    assert (recorded, requests(checkpoints)) == ([], 0)


def test_a_task_that_only_read_the_pull_request_does_not_hold_it(checkpoints: Checkpoints) -> None:
    """Only a task in a working role, or named by the title, works on a pull request (`OWNING_ROLES`)."""
    switched(checkpoints, facts(**UNCLASSED, draft=True), task="working")
    repo, number = pull_of(checkpoints)
    pool = checkpoints.outbox.desk.hub.pool
    with pool.connection() as connection:
        assert selfmerge.worked_on(connection, repo, number)
        assert not selfmerge.worked_on(connection, repo, number + 1)


def test_a_build_of_a_draft_is_finished_only_while_the_switch_is_on() -> None:
    draft = built({**BUILT, "draft": True})
    assert not hubdecide.finished_of(draft)
    selfmerge._BOUND[0] = True
    assert hubdecide.finished_of(draft)
    assert hubdecide.finished_of(draft, records=True)
    assert not hubdecide.finished_of(built({**BUILT, "draft": True, "review2": "defects"}))


# --------------------------------------------------------- Review 2 follows the merge (ADR-1153, amendment 2026-12-24)


def unreviewed(checkpoints: Checkpoints, review2: str) -> None:
    """The reader's row names no clean Review 2 of the head."""
    checkpoints.outbox.desk.execute(
        "UPDATE hub.core_pull SET review2_on_head = %s, review2_result = %s WHERE number = %s",
        review2 == "defects",
        "defects" if review2 == "defects" else None,
        NUMBER,
    )


def test_review_2_follows_the_merge_only_into_the_base_the_setting_names_and_while_the_switch_is_on() -> None:
    selfmerge._BOUND[0] = True
    named = {"review2_after": "develop"}
    assert selfmerge.review2_after(named, "develop")
    assert not selfmerge.review2_after(named, "next")  # retargeted since: never the rule of the old base
    for unnamed in (None, {}, {"review2_after": None}):
        assert not selfmerge.review2_after(unnamed, "develop")
    selfmerge._BOUND[0] = False
    assert not selfmerge.review2_after(named, "develop")


@pytest.mark.parametrize("review2", ["missing", "defects"])
def test_a_clean_review_1_and_green_checks_merge_where_review_2_follows(checkpoints: Checkpoints, review2: str) -> None:
    switched(checkpoints, facts(**UNCLASSED, review2=review2), repo=AGENT)
    unreviewed(checkpoints, review2)
    assert hub_pass(checkpoints) == 1
    assert requests(checkpoints) == 1


@pytest.mark.parametrize("held", ["elsewhere", "off", "review1", "checks"])
def test_everything_but_review_2_still_holds_there(checkpoints: Checkpoints, held: str) -> None:
    changes = {"review1": {"review1": "defects"}, "checks": {"checks": "pending"}}.get(held, {})
    repo = OTHER if held == "elsewhere" else AGENT
    switched(checkpoints, facts(**UNCLASSED, **{"review2": "missing", **changes}), on=held != "off", repo=repo)
    unreviewed(checkpoints, "missing")
    assert hub_pass(checkpoints) == 0
    assert requests(checkpoints) == 0


def test_a_draft_whose_session_still_runs_review_2_is_taken_out_of_draft_once_its_checks_are_green(
    checkpoints: Checkpoints, recorded: list[str]
) -> None:
    waiting = facts(**UNCLASSED, draft=True, review2="missing", checks="pending")
    switched(checkpoints, waiting, task="working", repo=AGENT)
    unreviewed(checkpoints, "missing")
    hub_pass(checkpoints)
    assert recorded == []  # nothing but the checks is left to wait for, so the draft stays until they passed
    hubdecide.TRIED.clear()
    finished(checkpoints, facts(**UNCLASSED, draft=True, review2="missing"))
    checkpoints.outbox.desk.execute("UPDATE hub.core_pull SET draft = true WHERE number = %s", NUMBER)
    unreviewed(checkpoints, "missing")
    hub_pass(checkpoints)
    assert len(recorded) == 1


def test_a_reason_is_told_after_a_clean_review_1_only_where_review_2_follows() -> None:
    red = SimpleNamespace(review1="clean", review2="missing", light_missing=False, red_checks=True, checks="failure",
                          guard="success", migrations="success")  # fmt: skip
    after = conditions.Conditions(review2_after=True)
    assert store._told("checks", red, after)  # type: ignore[arg-type]
    assert not store._told("checks", red, conditions.Conditions())  # type: ignore[arg-type]
    assert not store._told("checks", red)  # type: ignore[arg-type]
