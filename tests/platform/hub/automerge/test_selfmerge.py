"""U-HUB-automerge (KONZEPT E-60, supplement of 2026-12-24; switch `hub_self_merge`, `agent_hub.automerge.selfmerge`):
the hub merges every finished pull request by itself - of an admin's task, a head in no class too, and a finished draft
is taken out of draft first, also while a session still works -, and everything that holds a merge back still does.

Red on the old state: a head in no class waited `not_eligible` for a person, and a finished draft waited for a device's
report."""

from __future__ import annotations

from collections.abc import Iterator
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub.automerge import conditions, hubdecide, selfmerge, store
from agent_hub.crypto.ids import uuid7
from agent_hub.features import HUB_SELF_MERGE, Switches
from agent_hub.merging import policy
from agent_hub.operations import readying
from agent_hub.sessions import prompts
from tests.platform.hub.automerge.support import NUMBER, by_admin, creation, merge_rule
from tests.platform.hub.automerge.test_decision import (
    NEW_HEAD,
    events,
    facts,
    full,
    merge_item,
    mode,
    ready,
    setting,
    shown,
)
from tests.platform.hub.automerge.test_executor_handover import core_repo, request_of
from tests.platform.hub.automerge.test_hubdecide import finished, hub_pass, hub_rows, requests, state_of
from tests.platform.hub.automerge.test_hubfacts_lifecycle import BUILT, built
from tests.platform.hub.automerge.test_merge_orders import order, owner
from tests.platform.hub.contexts.support import Checkpoints

UNCLASSED = {"change_class": "none"}


@pytest.fixture(autouse=True)
def fresh_memory() -> Iterator[None]:
    hubdecide.WAITING.clear()
    before = selfmerge._BOUND[0]
    yield
    selfmerge._BOUND[0] = before
    hubdecide.WAITING.clear()
    policy.set_hand_over(False)
    policy.configure()


@pytest.fixture
def owner_role(owner: psycopg.Connection[Any]) -> psycopg.Connection[Any]:
    """The owner's connection to the database (`owner` is a helper of the merge orders here)."""
    return owner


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


def test_a_finished_draft_is_taken_out_of_draft(checkpoints: Checkpoints, recorded: list[str]) -> None:
    """The hub's own pass records the Ready and keeps it; the merge follows once the pull request is no draft."""
    switched(checkpoints, facts(**UNCLASSED, draft=True))
    assert hub_pass(checkpoints) == 0  # a Ready is no hand-over
    assert len(recorded) == 1
    assert state_of(checkpoints)[4] is not None  # the head is marked readied
    assert store.READIED in [row[0] for row in hub_rows(checkpoints)]
    assert requests(checkpoints) == 0
    # the same head is readied once
    hubdecide.WAITING.clear()
    assert hub_pass(checkpoints) == 0
    assert len(recorded) == 1
    # the reader sees it out of draft: the merge is handed over at once
    hubdecide.WAITING.clear()
    finished(checkpoints, facts(**UNCLASSED))
    checkpoints.outbox.desk.execute("UPDATE hub.core_pull SET draft = false WHERE number = %s", NUMBER)
    assert hub_pass(checkpoints) == 1


@pytest.mark.parametrize(
    ("ended", "attempts", "again"),
    [
        ("failed", 1, True),
        ("stale", 2, True),
        ("refused:unsent_timeout", 0, True),  # it never left the hub: no attempt
        ("refused:github_502", 0, True),  # GitHub failed in passing: no attempt either
        ("failed", readying.MAX_ATTEMPTS, False),
        (None, 1, False),
    ],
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
    hubdecide.WAITING.clear()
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
    hubdecide.WAITING.clear()
    assert hub_pass(checkpoints) == 0
    assert any(entry.again for entry in hubdecide.WAITING.values())  # decided, and rolled back: it waits
    assert len(recorded) == 1
    assert state_of(checkpoints)[4] == before  # still marked: a later pass looks again
    finished(checkpoints, facts(**UNCLASSED, draft=True))
    hubdecide.WAITING.clear()
    hub_pass(checkpoints)
    assert len(recorded) == 2


@pytest.mark.parametrize("state", ["scheduling", "starting", "working"])
def test_a_working_session_does_not_hold_an_admins_draft(
    checkpoints: Checkpoints, recorded: list[str], state: str
) -> None:
    """The owner's decision of 2026-12-26: once both reviews of the head are clean, the draft goes at once, also while a
    session of its task still works (red on the old state: it waited until the session rested)."""
    switched(checkpoints, facts(**UNCLASSED, draft=True), task=state)
    hub_pass(checkpoints)
    assert len(recorded) == 1
    # out of draft: the merge is handed over in the next pass, the session still at work
    hubdecide.WAITING.clear()
    finished(checkpoints, facts(**UNCLASSED))
    checkpoints.outbox.desk.execute("UPDATE hub.core_pull SET draft = false WHERE number = %s", NUMBER)
    assert hub_pass(checkpoints) == 1
    assert requests(checkpoints) == 1


def test_a_prompt_not_delivered_yet_does_not_hold_an_admins_draft(
    checkpoints: Checkpoints, recorded: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    waiting = {"any": SimpleNamespace(pending=("prompt",))}
    monkeypatch.setattr(prompts, "routing_of", lambda _connection, _sessions: waiting)
    switched(checkpoints, facts(**UNCLASSED, draft=True))
    hub_pass(checkpoints)
    assert len(recorded) == 1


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


# ------------------------------------------------------------------ only an admin's pull request (owner, 2026-12-26)


def members(checkpoints: Checkpoints, *, admin: bool = False) -> None:
    """The person whose task created the pull request is a member of the organization, or an admin again."""
    [(task,)] = checkpoints.outbox.desk.rows(
        "SELECT task_id::text FROM hub.core_pull_task WHERE number = %s AND role = 'created'", NUMBER
    )
    by_admin(checkpoints, task, admin=admin)


def other_task(checkpoints: Checkpoints, *, admin: bool) -> str:
    """Another task of the workgroup, started by the organization's admin or by its reader, a member."""
    desk, scene_ = checkpoints.outbox.desk, checkpoints.scene
    task, _session = checkpoints.outbox.session()
    desk.execute(
        "UPDATE hub.task SET owner_id = %s WHERE id = %s", scene_.admin.id if admin else scene_.reader.id, task
    )
    return str(task)


@pytest.mark.parametrize("draft", [False, True])
@pytest.mark.parametrize("repo", [OTHER, AGENT])
def test_a_members_pull_request_waits_for_an_admin(
    checkpoints: Checkpoints, recorded: list[str], repo: str, *, draft: bool
) -> None:
    """In every repository, also with the link set `on` (`ready`): nothing is merged, nothing taken out of draft, and
    the report says why (red on the old state: the hub merged every finished pull request)."""
    switched(checkpoints, facts(**UNCLASSED, draft=draft), repo=repo)
    members(checkpoints)
    assert setting(checkpoints, "on")[0] == 200
    assert hub_pass(checkpoints) == 0
    assert (recorded, requests(checkpoints)) == ([], 0)
    [found] = full(checkpoints, merge_item(facts(**UNCLASSED, draft=draft)))
    assert (found["state"], found["reason"], found["ready"]) == ("waiting", "not_admin", None)
    assert (recorded, requests(checkpoints)) == ([], 0)
    assert shown(checkpoints)["reason"] == "not_admin"
    assert events(checkpoints)[-1] == ("waiting", "not_admin", None)


def test_the_working_mode_and_a_class_of_a_member_merge_nothing(checkpoints: Checkpoints) -> None:
    switched(checkpoints, facts(change_class="tests"))
    members(checkpoints)
    [(task,)] = checkpoints.outbox.desk.rows("SELECT DISTINCT task_id::text FROM hub.pr_link")
    mode(checkpoints, task)
    assert hub_pass(checkpoints) == 0
    [found] = full(checkpoints, merge_item(facts(change_class="tests")))
    assert (found["reason"], requests(checkpoints)) == ("not_admin", 0)


def test_a_role_that_changed_counts_at_once(checkpoints: Checkpoints) -> None:
    """The role is read by the statement that decides: a member made admin is merged with the next pass, an admin who
    became a member, or left the organization, is not."""
    switched(checkpoints, facts(**UNCLASSED))
    desk = checkpoints.outbox.desk
    members(checkpoints)
    assert hub_pass(checkpoints) == 0
    person = checkpoints.scene.writer.id
    desk.execute("UPDATE hub.org_member SET role = 'admin', removed_seq = 999 WHERE principal_id = %s", person)
    assert hub_pass(checkpoints) == 0  # an admin who left
    desk.execute("UPDATE hub.org_member SET removed_seq = NULL WHERE principal_id = %s", person)
    assert hub_pass(checkpoints) == 1


@pytest.mark.parametrize("unknown", ["no task", "title", "pushed", "asked", "a task the hub does not know"])
def test_a_pull_request_whose_person_is_unknown_is_not_merged(
    checkpoints: Checkpoints, owner_role: psycopg.Connection[Any], unknown: str
) -> None:
    """Without a creation the hub knows it is no admin's: opened on GitHub, or an admin's task only names it in its
    title, pushed to it or watches it."""
    switched(checkpoints, facts(**UNCLASSED))
    desk = checkpoints.outbox.desk
    repo, _number = pull_of(checkpoints)
    admins_task = other_task(checkpoints, admin=True)
    owner_role.execute("ALTER TABLE hub.core_pull_task DISABLE TRIGGER USER")
    owner_role.execute("UPDATE hub.core_pull_task SET role = 'read' WHERE number = %s", (NUMBER,))
    owner_role.execute("ALTER TABLE hub.core_pull_task ENABLE TRIGGER USER")
    if unknown == "title":
        desk.execute(
            "INSERT INTO hub.core_pull_task (id, org_id, repo_id, number, task_id, source, at)"
            " VALUES (%s, %s, %s, %s, %s, 'title', now())", uuid7(), desk.org, str(repo), NUMBER, admins_task,
        )  # fmt: skip
    elif unknown == "a task the hub does not know":
        creation(checkpoints, str(repo), uuid7())
    elif unknown != "no task":
        creation(checkpoints, str(repo), admins_task, role=unknown)
    assert hub_pass(checkpoints) == 0
    assert requests(checkpoints) == 0
    creation(checkpoints, str(repo), admins_task)
    if unknown != "a task the hub does not know":  # all who created it are admins now
        assert hub_pass(checkpoints) == 1


@pytest.mark.parametrize(("creator", "merged"), [("admin", 1), ("member", 0), ("both", 0)])
def test_of_several_tasks_the_one_that_created_it_counts(checkpoints: Checkpoints, creator: str, merged: int) -> None:
    """An admin's task that reviewed or fixed a member's pull request does not make it an admin's, and a member's task
    that worked on an admin's takes nothing away."""
    switched(checkpoints, facts(**UNCLASSED))
    members(checkpoints, admin=creator != "member")
    repo, _number = pull_of(checkpoints)
    worker = other_task(checkpoints, admin=creator == "member")
    for role in ("pushed", "reviewed", "resolved_conflicts", "merged"):
        creation(checkpoints, str(repo), worker, role=role)
    if creator == "both":
        creation(checkpoints, str(repo), worker)
    assert hub_pass(checkpoints) == merged
    assert requests(checkpoints) == merged


@pytest.mark.parametrize("draft", [False, True])
def test_an_admins_order_merges_a_members_pull_request(
    checkpoints: Checkpoints, recorded: list[str], *, draft: bool
) -> None:
    switched(checkpoints, facts(**UNCLASSED, draft=draft), repo=OTHER)
    members(checkpoints)
    assert hub_pass(checkpoints) == 0
    [(task,)] = checkpoints.outbox.desk.rows("SELECT DISTINCT task_id::text FROM hub.pr_link")
    assert order(checkpoints, person_id=owner(checkpoints, task), repo=OTHER)[0] == 200
    hubdecide.WAITING.clear()
    hub_pass(checkpoints)
    assert (len(recorded), requests(checkpoints)) == ((1, 0) if draft else (0, 1))


def test_the_task_of_a_members_pull_request_is_told_once_that_a_person_merges_it(checkpoints: Checkpoints) -> None:
    switched(checkpoints, facts(**UNCLASSED))
    members(checkpoints)
    [found] = full(checkpoints, merge_item(facts(**UNCLASSED)))
    assert (found["tell"]["event"], found["tell"]["reason"]) == ("waiting", "not_admin")
    [again] = full(checkpoints, merge_item(facts(**UNCLASSED)))
    assert again["tell"] is None


def test_a_members_red_checks_are_told_as_before(checkpoints: Checkpoints) -> None:
    red = facts(**UNCLASSED, checks="failure", red_checks=True)
    switched(checkpoints, red)
    members(checkpoints)
    [found] = full(checkpoints, merge_item(red))
    assert (found["reason"], found["tell"]["reason"]) == ("not_admin", "checks")


def test_the_light_checks_of_a_members_head_still_start(checkpoints: Checkpoints) -> None:
    bare = facts(**UNCLASSED, checks="none", review2="missing", light_missing=True)
    switched(checkpoints, bare)
    members(checkpoints)
    [found] = full(checkpoints, merge_item(bare))
    assert found["reason"] == "not_admin"
    assert found["dispatch"] is not None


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


def test_a_clean_review_1_and_green_checks_merge_where_review_2_follows(checkpoints: Checkpoints) -> None:
    switched(checkpoints, facts(**UNCLASSED, review2="missing"), repo=AGENT)
    unreviewed(checkpoints, "missing")
    assert hub_pass(checkpoints) == 1
    assert requests(checkpoints) == 1


@pytest.mark.parametrize("draft", [False, True])
@pytest.mark.parametrize("known", [False, True])
def test_a_review_2_with_defects_holds_ready_and_the_merge_also_where_it_follows(
    checkpoints: Checkpoints, recorded: list[str], *, draft: bool, known: bool
) -> None:
    """Red before (DFXswiss/agent#3120: merged three minutes after its Review 2 had recorded a merge blocker). `known`:
    the reader's row names the review as well, so the pass does not even take the pull request; without it the facts
    alone hold it."""
    switched(checkpoints, facts(**UNCLASSED, review2="defects", draft=draft), repo=AGENT)
    unreviewed(checkpoints, "defects" if known else "missing")
    hub_pass(checkpoints)
    assert (recorded, requests(checkpoints)) == ([], 0)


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
    hubdecide.WAITING.clear()
    finished(checkpoints, facts(**UNCLASSED, draft=True, review2="missing"))
    checkpoints.outbox.desk.execute("UPDATE hub.core_pull SET draft = true WHERE number = %s", NUMBER)
    unreviewed(checkpoints, "missing")
    hub_pass(checkpoints)
    assert len(recorded) == 1


def test_a_reason_is_told_after_a_clean_review_1_only_where_review_2_follows() -> None:
    red = SimpleNamespace(review1="clean", review2="missing", light_missing=False, red_checks=True, checks="failure",
                          guard="success", migrations="success", checks_running=False, workflow_red=False,
                          tell_judged=True)  # fmt: skip
    after = conditions.Conditions(review2_after=True)
    assert store._told("checks", red, after)  # type: ignore[arg-type]
    assert not store._told("checks", red, conditions.Conditions())  # type: ignore[arg-type]
    assert not store._told("checks", red)  # type: ignore[arg-type]
    red.review2 = "defects"  # such a head is not finished: its Review 2 holds it (amendment of 2026-12-27)
    assert not store._told("checks", red, after)  # type: ignore[arg-type]
