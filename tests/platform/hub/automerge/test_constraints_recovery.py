"""U-HUB-automerge (ADR-1316 D-7, amendment of 2026-12-31): a save of the workgroup's settings never stops its merges
silently.

Through the hub's own routes, its own pass (`hubdecide.decide_finished`) and its merge executor:

- a save by the person's connected agent ends in the same merge as the same save by the person;
- a save whose publication was lost leaves the merges waiting with the cause and the repair by name; the publication at
  any later time repairs it without a new settings event, and the hub takes the waiting merges up again itself;
- disputed constraints hold the merges until the next settings event;
- the organization's admins are told once per settings event, and never for a normal save.

Red on the old state: the agent's publication was `not_settings_author`, nothing named the cause and nobody was told."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any
from uuid import UUID

import pytest

from agent_hub.automerge import hubdecide, selfmerge, unlinked
from agent_hub.features import Switches
from agent_hub.mergepolicy import constraints
from agent_hub.mergepolicy.kept import BLOCKERS, REPAIRS, told
from agent_hub.merging import executor, policy
from agent_hub.merging.requests import REASON_TEXTS
from agent_hub.notifications import constraints as alarm
from agent_hub.notifications import signals as notification_signals
from tests.platform.hub.automerge.test_decision import decided, events, facts, merge_item, ready, shown
from tests.platform.hub.automerge.test_executor_handover import core_repo, merging_policy_configure
from tests.platform.hub.automerge.test_hubdecide import finished, hub_pass, requests
from tests.platform.hub.automerge.test_merge_owners import PROTECTED, creator, named, unlink
from tests.platform.hub.automerge.test_selfmerge import switched
from tests.platform.hub.contexts.support import Checkpoints
from tests.platform.hub.merging.support import Engine, Writer
from tests.platform.hub.merging.test_merge_constraints import MISMATCH, STALE, body, connected_agent, publish, state
from tests.platform.hub.tasks.support import audit_rows

NOT_AUTHOR = (409, {"error": "conflict", "detail": {"reason": constraints.NOT_AUTHOR}})
UNJUDGED = "constraints_unjudged"


@pytest.fixture(autouse=True)
def bound(checkpoints: Checkpoints) -> Iterator[None]:
    """The notification worker of the running hub, and the process's memory of this module's subjects empty."""

    def clear() -> None:
        for memory in (hubdecide.WAITING, unlinked.TOLD, unlinked.LEFT, alarm._SEEN):
            memory.clear()
        selfmerge.bind(Switches("prd"))

    clear()
    notification_signals.bind(checkpoints.outbox.hub.app.state.hub)
    yield
    notification_signals.wait()
    notification_signals.bind(None)
    clear()
    policy.set_hand_over(False)
    policy.configure()


def saved(checkpoints: Checkpoints, actor: Any) -> tuple[int, str]:
    """The settings saved by `actor` through the route of the events, not published yet; `(scope_seq, ID)`."""
    scene = checkpoints.scene
    stored = scene.post(actor, scene.wg_event(actor))
    assert stored.status_code == 200, stored.text
    [(seq, ident)] = checkpoints.outbox.desk.rows(
        "SELECT scope_seq, id::text FROM hub.event WHERE scope_id = %s AND kind = 'settings.workgroup'"
        " ORDER BY scope_seq DESC LIMIT 1",
        scene.wg,
    )
    return int(seq), str(ident)


def alarms(checkpoints: Checkpoints) -> list[tuple[str, str]]:
    """`(ref, recipient)` of every notification of the merge constraints, once the worker is done."""
    notification_signals.wait()
    rows = checkpoints.outbox.desk.rows(
        "SELECT ref, recipient_id::text, wg_id::text FROM hub.notification WHERE kind = %s ORDER BY created_at, ref",
        alarm.KIND,
    )
    assert {row[2] for row in rows} <= {str(checkpoints.scene.wg)}
    return sorted((str(row[0]), str(row[1])) for row in rows)


def one_each(checkpoints: Checkpoints, ref: str) -> list[tuple[str, str]]:
    """Exactly one notification `ref` for every admin of the organization (`alarms`): the scene's admin and the owner
    of the link's task, whom the scene makes an admin so the hub merges their pull requests (`support.by_admin`)."""
    desk = checkpoints.outbox.desk
    rows = desk.rows(
        "SELECT principal_id::text FROM hub.org_member WHERE org_id = %s AND kind = 'user' AND role = 'admin'", desk.org
    )
    found = sorted((ref, str(row[0])) for row in rows)
    assert (ref, checkpoints.scene.admin.id) in found
    assert len(found) == 2
    return found


def later(checkpoints: Checkpoints) -> None:
    """The time a publication that follows its save has passed (`constraints.GRACE`)."""
    checkpoints.outbox.hub.clock.advance(alarm.GRACE.total_seconds() + 1)


def waits(checkpoints: Checkpoints) -> None:
    """A report decides the finished link: it waits for the constraints."""
    [found] = decided(checkpoints, merge_item(facts()))
    assert (found["state"], found["reason"], found["attempt"]) == ("waiting", UNJUDGED, None)


@pytest.mark.parametrize("saved_by", ["person", "agent"])
def test_a_save_by_the_agent_ends_in_the_same_merge_as_one_by_the_person(
    checkpoints: Checkpoints, saved_by: str
) -> None:
    """The first settings event of the workgroup, after the defaults were kept without one. Red on the old state for the
    agent: its publication was refused, and the hub never handed the merge to its executor."""
    engine, writer = Engine(), Writer()
    merging_policy_configure(engine)
    hub, person = checkpoints.outbox.hub, checkpoints.scene.admin
    ready(checkpoints)
    core_repo(checkpoints, keep=False)
    assert publish(checkpoints, body(), person)[0] == 200  # kept with `scope_seq` 0
    actor = person if saved_by == "person" else connected_agent(checkpoints)
    seq, event = saved(checkpoints, actor)
    assert state(checkpoints) == "stale"
    finished(checkpoints, facts())
    assert hub_pass(checkpoints) == 0
    assert requests(checkpoints) == 0
    status, kept = publish(checkpoints, body(seq, event), actor)
    assert (status, kept["scope_seq"], kept["event_id"], kept["published_by"]) == (200, seq, event, person.id), kept
    assert state(checkpoints) == "current"
    assert hub_pass(checkpoints) == 1
    assert executor.run_pass(hub.pool, hub.clock, assessor=engine, writer=writer) == 1
    assert len(writer.calls) == 1
    assert decided(checkpoints, merge_item(facts())) == [{"state": "merged", "reason": None, "attempt": None}]
    assert alarms(checkpoints) == []  # a normal save tells nobody


def test_a_lost_publication_is_named_told_and_repaired_later_and_the_merge_resumes_itself(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch
) -> None:
    ready(checkpoints)
    core_repo(checkpoints)
    seq, event = saved(checkpoints, checkpoints.scene.writer)  # the second request never came
    assert state(checkpoints) == "stale"
    waits(checkpoints)
    assert shown(checkpoints)["detail"] == {"code": "stale", "message": REPAIRS["stale"]}
    assert "agent-platform wg settings publish --wg <wg_id>" in REPAIRS["stale"]
    assert all(text.isascii() and text.isprintable() and len(text) <= 200 for text in REPAIRS.values())
    assert events(checkpoints)[-1] == ("waiting", UNJUDGED, "stale")
    assert alarms(checkpoints) == []  # the publication may still be on its way
    later(checkpoints)
    waits(checkpoints)
    told_once = one_each(checkpoints, f"stale:{seq}")
    assert alarms(checkpoints) == told_once
    alarm._SEEN.clear()  # another process of the hub, or a restart: still at most once
    waits(checkpoints)
    assert alarms(checkpoints) == told_once
    finished(checkpoints, facts())
    assert hub_pass(checkpoints) == 0
    assert hub_pass(checkpoints) == 0  # it waits its turn
    woken: list[str] = []
    monkeypatch.setattr(hubdecide, "wake", woken.append)
    [(before,)] = checkpoints.outbox.desk.rows("SELECT count(*) FROM hub.event WHERE kind = 'settings.workgroup'")
    assert publish(checkpoints, body(seq, event))[0] == 200  # the same request, long after the save
    assert checkpoints.outbox.desk.rows("SELECT count(*) FROM hub.event WHERE kind = 'settings.workgroup'") == [
        (before,)
    ]
    assert hubdecide.JOB in woken
    assert hub_pass(checkpoints) == 1  # by the hub alone: no device reported
    assert (requests(checkpoints), shown(checkpoints)["state"]) == (1, "merging")
    assert shown(checkpoints).get("detail") is None


def test_a_merge_that_first_waits_right_after_the_save_tells_the_admins_later_without_an_event(
    checkpoints: Checkpoints,
) -> None:
    """The first decision falls into the time a publication may still take (`constraints.GRACE`), and then nothing
    happens any more: no report, no build, no other merge. The hub's own pass decides the waiting link again; it keeps
    only why the link waits (`store.name_wait`), with the cause and its repair and one audit row, and the admins learn
    of it all the same."""
    ready(checkpoints)
    core_repo(checkpoints)
    seq, _event = saved(checkpoints, checkpoints.scene.writer)
    finished(checkpoints, facts())
    assert hub_pass(checkpoints) == 0
    assert (shown(checkpoints)["reason"], shown(checkpoints)["detail"]) == (UNJUDGED, told("stale"))
    audited = events(checkpoints)
    assert audited[-1] == ("waiting", UNJUDGED, "stale")
    assert alarms(checkpoints) == []
    checkpoints.outbox.hub.clock.advance(hubdecide.TRIED_SECONDS + 1)
    assert hub_pass(checkpoints) == 0
    assert alarms(checkpoints) == one_each(checkpoints, f"stale:{seq}")
    waits(checkpoints)  # a device's report finds the cause named already
    assert events(checkpoints) == audited


def test_the_hubs_own_pass_names_a_new_cause_of_the_same_wait(checkpoints: Checkpoints) -> None:
    """A lost publication, then a dispute: the link shows the repair of the dispute without a device's report."""
    ready(checkpoints)
    core_repo(checkpoints)
    seq, event = saved(checkpoints, checkpoints.scene.writer)
    finished(checkpoints, facts())
    assert hub_pass(checkpoints) == 0
    assert shown(checkpoints)["detail"] == told("stale")
    assert publish(checkpoints, body(seq, event))[0] == 200
    assert publish(checkpoints, body(seq, event, separate_duties=True)) == MISMATCH
    checkpoints.outbox.hub.clock.advance(hubdecide.TRIED_SECONDS + 1)
    assert hub_pass(checkpoints) == 0
    assert shown(checkpoints)["detail"] == told("disputed")
    assert events(checkpoints)[-2:] == [("waiting", UNJUDGED, "stale"), ("waiting", UNJUDGED, "disputed")]


def test_disputed_constraints_hold_the_merges_until_the_next_save(checkpoints: Checkpoints) -> None:
    scene = checkpoints.scene
    ready(checkpoints)
    core_repo(checkpoints, keep=False)
    seq, event = saved(checkpoints, scene.writer)
    assert publish(checkpoints, body(seq, event))[0] == 200
    other = body(seq, event, separate_duties=True)
    assert publish(checkpoints, other) == MISMATCH
    told_once = one_each(checkpoints, f"disputed:{seq}")
    assert alarms(checkpoints) == told_once  # at once, before any merge waits
    assert publish(checkpoints, body(seq, event)) == MISMATCH  # the same event is never published again
    assert publish(checkpoints, other) == MISMATCH
    waits(checkpoints)
    assert shown(checkpoints)["detail"] == told("disputed")
    assert events(checkpoints)[-1] == ("waiting", UNJUDGED, "disputed")
    later(checkpoints)
    waits(checkpoints)
    assert alarms(checkpoints) == told_once
    newer, ident = saved(checkpoints, scene.writer)
    waits(checkpoints)  # the cause changed: shown and audited again
    assert events(checkpoints)[-1] == ("waiting", UNJUDGED, "stale")
    assert publish(checkpoints, body(newer, ident))[0] == 200
    assert decided(checkpoints, merge_item(facts()))[0]["state"] == "merging"
    assert alarms(checkpoints) == told_once


def test_a_publication_of_somebody_else_tells_every_admin_at_once(checkpoints: Checkpoints) -> None:
    scene, desk = checkpoints.scene, checkpoints.outbox.desk
    desk.execute(
        "UPDATE hub.org_member SET role = 'admin' WHERE org_id = %s AND principal_id = %s", desk.org, scene.writer.id
    )
    seq, event = saved(checkpoints, scene.writer)
    assert publish(checkpoints, body(seq, event), scene.admin) == NOT_AUTHOR
    both = {(f"stale:{seq}", scene.admin.id), (f"stale:{seq}", scene.writer.id)}
    assert set(alarms(checkpoints)) == both
    assert publish(checkpoints, body(seq, event), scene.admin) == NOT_AUTHOR
    assert len(alarms(checkpoints)) == 2  # once per admin and settings event
    assert publish(checkpoints, body(seq, event))[0] == 200
    assert publish(checkpoints, body(seq, event, separate_duties=True)) == MISMATCH
    assert len(alarms(checkpoints)) == 2  # another cause of the same event


def test_what_no_admin_is_told_of(checkpoints: Checkpoints) -> None:
    """A workgroup without settings and publication, and a publication a newer save overtook."""
    ready(checkpoints)
    core_repo(checkpoints, keep=False)
    waits(checkpoints)
    assert shown(checkpoints)["detail"] == told("unpublished")
    older, event = saved(checkpoints, checkpoints.scene.writer)
    saved(checkpoints, checkpoints.scene.writer)
    assert publish(checkpoints, body(older, event)) == STALE
    assert alarms(checkpoints) == []


def test_a_refused_request_names_the_cause_and_its_repair(checkpoints: Checkpoints) -> None:
    """The settings are saved between the hand-over and the assessment: the request ends with the rule `merge_criteria`
    and, right behind it, the cause; the admins are told by it as well. The publication lets the hub order the same head
    again by itself."""
    engine, writer = Engine(refuse=("merge_criteria", "checks")), Writer()
    merging_policy_configure(engine)
    hub = checkpoints.outbox.hub
    ready(checkpoints)
    core_repo(checkpoints)
    assert decided(checkpoints, merge_item(facts()))[0]["state"] == "merging"
    seq, event = saved(checkpoints, checkpoints.scene.writer)
    later(checkpoints)
    executor.run_pass(hub.pool, hub.clock, assessor=engine, writer=writer)
    assert writer.calls == []
    [(found, blockers)] = checkpoints.outbox.desk.rows("SELECT state, blockers FROM hub.merge_request")
    assert (found, blockers) == ("refused", ["merge_criteria", "merge_criteria_stale", "checks"])
    assert REASON_TEXTS[BLOCKERS["stale"]] == REPAIRS["stale"]
    assert alarms(checkpoints) == one_each(checkpoints, f"stale:{seq}")
    finished(checkpoints, facts())
    hub_pass(checkpoints)  # takes the refusal of the request
    assert requests(checkpoints) == 1  # nothing is ordered while the constraints are stale
    assert publish(checkpoints, body(seq, event))[0] == 200
    hub_pass(checkpoints)
    assert (requests(checkpoints), shown(checkpoints)["state"]) == (2, "merging")


def test_a_pull_request_without_a_link_names_the_cause_as_well(checkpoints: Checkpoints) -> None:
    switched(checkpoints, facts(**PROTECTED))
    named(checkpoints, creator(checkpoints))
    unlink(checkpoints)
    seq, event = saved(checkpoints, checkpoints.scene.writer)
    later(checkpoints)
    finished(checkpoints, facts(**PROTECTED))
    assert hub_pass(checkpoints) == 0
    rows = audit_rows(checkpoints.outbox.desk, unlinked.AUDIT)
    assert [(row[3]["reason"], row[3].get("cause")) for row in rows] == [(UNJUDGED, "stale")]
    assert alarms(checkpoints) == one_each(checkpoints, f"stale:{seq}")
    assert publish(checkpoints, body(seq, event))[0] == 200
    assert hub_pass(checkpoints) == 1


def test_the_causes_of_several_workgroups_are_read_at_once(checkpoints: Checkpoints) -> None:
    hub, wg, unknown = checkpoints.outbox.hub, UUID(str(checkpoints.scene.wg)), UUID(int=7)
    seq, _event = saved(checkpoints, checkpoints.scene.writer)
    with hub.pool.connection() as connection:
        found = constraints.causes(connection, [wg, unknown])
    assert (found[wg].state, found[wg].scope_seq) == ("stale", seq)
    assert found[wg].received_at is not None
    assert found[unknown].state == "unpublished"
