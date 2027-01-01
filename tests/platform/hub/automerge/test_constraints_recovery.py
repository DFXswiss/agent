"""U-HUB-automerge (ADR-1316 D-7, amendment of 2026-12-31): a save of the workgroup's settings never stops its merges
silently.

Through the hub's own routes, its own pass (`hubdecide.sweep`, `hubdecide.decide_finished`) and its merge executor:

- a save by the person's connected agent ends in the same merge as the same save by the person;
- a save whose publication was lost leaves the merges waiting with the cause and the repair by name; the publication at
  any later time repairs it without a new settings event, and the hub takes the waiting merges up again itself;
- so it does with the merges people ordered that were refused for nothing else meanwhile (`agent_hub.merging.resume`),
  and with no other refused one;
- disputed constraints hold the merges until the next settings event;
- the organization's admins are told once per settings event and cause, whether a merge waits or not, and never for a
  normal save.

Red on the old state: the agent's publication was `not_settings_author`, nothing named the cause and nobody was told."""

from __future__ import annotations

from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from pathlib import Path
from typing import Any, cast
from uuid import UUID

import pytest

from agent_hub.automerge import hubdecide, selfmerge, unlinked
from agent_hub.db import migrate
from agent_hub.features import Switches
from agent_hub.mergepolicy import constraints
from agent_hub.mergepolicy.kept import BLOCKERS, REPAIRS, told
from agent_hub.merging import executor, policy, resume
from agent_hub.merging.requests import COLUMNS, REASON_TEXTS
from agent_hub.notifications import constraints as alarm
from agent_hub.notifications import signals as notification_signals
from tests.platform.hub.agents.support import stored_agent
from tests.platform.hub.automerge.test_decision import decided, events, facts, merge_item, ready, shown
from tests.platform.hub.automerge.test_executor_handover import core_repo, merging_policy_configure
from tests.platform.hub.automerge.test_hubdecide import finished, hub_pass, requests
from tests.platform.hub.automerge.test_merge_owners import PROTECTED, creator, named, unlink
from tests.platform.hub.automerge.test_selfmerge import switched
from tests.platform.hub.contexts.support import Checkpoints
from tests.platform.hub.merging.support import HEAD, Engine, Writer, ask, grant, grants_path, pull, set_pull
from tests.platform.hub.merging.test_merge_constraints import (
    MISMATCH,
    STALE,
    body,
    connected_agent,
    publish,
    ref_of,
    settings_event,
    state,
)
from tests.platform.hub.tasks.support import audit_rows

NOT_AUTHOR = (409, {"error": "conflict", "detail": {"reason": constraints.NOT_AUTHOR}})
UNJUDGED = "constraints_unjudged"


@pytest.fixture(autouse=True)
def bound(checkpoints: Checkpoints) -> Iterator[None]:
    """The notification worker of the running hub, and the process's memory of this module's subjects empty."""

    def clear() -> None:
        for memory in (hubdecide.WAITING, unlinked.TOLD, unlinked.LEFT):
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
    """The settings saved by `actor` through the route of the events, not published yet; `(scope_seq, ID)`. The event
    names the digest of the default constraints (`body()`), as a client writes it."""
    scene = checkpoints.scene
    stored = scene.post(actor, scene.wg_event(actor, ref=ref_of(body())))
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


def one_each(checkpoints: Checkpoints, ref: str, admins: int = 2) -> list[tuple[str, str]]:
    """Exactly one notification `ref` for every admin of the organization (`alarms`): the scene's admin and, with a
    link, the owner of its task, whom the scene makes an admin so the hub merges their pull requests
    (`support.by_admin`)."""
    desk = checkpoints.outbox.desk
    rows = desk.rows(
        "SELECT principal_id::text FROM hub.org_member WHERE org_id = %s AND kind = 'user' AND role = 'admin'", desk.org
    )
    found = sorted((ref, str(row[0])) for row in rows)
    assert (ref, checkpoints.scene.admin.id) in found
    assert len(found) == admins
    return found


def later(checkpoints: Checkpoints) -> None:
    """The time a publication that follows its save has passed (`constraints.GRACE`)."""
    checkpoints.outbox.hub.clock.advance(alarm.GRACE.total_seconds() + 1)


def sweep(checkpoints: Checkpoints) -> int:
    """The whole pass of the hub's job `automerge.hub_decide`."""
    return hubdecide.sweep(checkpoints.outbox.hub.app.state.hub)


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


@pytest.mark.parametrize("ref", ["", "mc1:abc", "mc1:" + "A" * 64, "content-free:1"])
def test_an_agents_save_that_names_no_digest_is_not_taken_and_the_merge_goes_on(
    checkpoints: Checkpoints, ref: str
) -> None:
    """A connected agent saves the settings with a tool that writes no digest of the merge constraints into the event,
    or none of its form: `POST /v1/events` refuses the event (`409 client_outdated`) and stores nothing, so the
    workgroup stays as it was - the same settings selected, its kept constraints `current`, nobody told - and the
    finished pull request that waits is merged. A person's own save without the digest is taken and published as
    before. Red without the refusal: the event is stored and selected, no publication sets its constraints, and the
    hub merges nothing for the workgroup until the settings are saved again."""
    engine, writer = Engine(), Writer()
    merging_policy_configure(engine)
    hub, scene, desk = checkpoints.outbox.hub, checkpoints.scene, checkpoints.outbox.desk
    person = scene.admin
    ready(checkpoints)
    core_repo(checkpoints, keep=False)
    assert publish(checkpoints, body(), person)[0] == 200  # kept with `scope_seq` 0
    agent = connected_agent(checkpoints)
    count = "SELECT count(*) FROM hub.event WHERE scope_id = %s AND kind = 'settings.workgroup'"
    # the contract of the request names the form of the digest, so the test client sends the other ones unchecked
    refused = scene.post(agent, scene.wg_event(agent, ref=ref), extensions={"contract": False})
    assert (refused.status_code, refused.json()["error"]) == (409, "client_outdated"), refused.text
    assert desk.rows(count, scene.wg) == [(0,)]
    assert state(checkpoints) == "current"
    finished(checkpoints, facts())
    assert hub_pass(checkpoints) == 1
    assert executor.run_pass(hub.pool, hub.clock, assessor=engine, writer=writer) == 1
    assert len(writer.calls) == 1
    assert decided(checkpoints, merge_item(facts())) == [{"state": "merged", "reason": None, "attempt": None}]
    assert alarms(checkpoints) == []
    # the person's own save without the digest, as a web client or tool from before writes it
    stored = scene.post(person, scene.wg_event(person))
    assert stored.status_code == 200, stored.text
    [(seq, ident)] = desk.rows(
        "SELECT scope_seq, id::text FROM hub.event WHERE scope_id = %s AND kind = 'settings.workgroup'", scene.wg
    )
    assert state(checkpoints) == "stale"
    assert publish(checkpoints, body(int(seq), ident), person)[0] == 200
    assert state(checkpoints) == "current"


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
    sweep(checkpoints)
    assert alarms(checkpoints) == []  # the publication may still be on its way
    later(checkpoints)
    waits(checkpoints)
    sweep(checkpoints)
    told_once = one_each(checkpoints, f"stale:{seq}")
    assert alarms(checkpoints) == told_once
    waits(checkpoints)
    sweep(checkpoints)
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
    assert sweep(checkpoints) == 0
    assert alarms(checkpoints) == one_each(checkpoints, f"stale:{seq}")
    waits(checkpoints)  # a device's report finds the cause named already
    assert events(checkpoints) == audited


def test_a_lost_publication_is_told_by_the_pass_when_no_merge_waits(checkpoints: Checkpoints) -> None:
    """Red before the stored state: only a waiting or refused merge told the admins, so a workgroup without one found
    out at its next merge. Two processes that tell at the same moment tell once (`told_seq`)."""
    scene, context = checkpoints.scene, checkpoints.outbox.hub.app.state.hub
    seq, _event = saved(checkpoints, scene.writer)
    sweep(checkpoints)
    assert alarms(checkpoints) == []
    later(checkpoints)
    wg = UUID(str(scene.wg))
    with ThreadPoolExecutor(2) as processes:
        list(processes.map(lambda _: alarm._work(context, wg), range(2)))
    told_once = one_each(checkpoints, f"stale:{seq}", admins=1)
    assert alarms(checkpoints) == told_once
    with context.pool.connection() as connection:
        assert connection.execute(alarm._UNTOLD, (context.clock(), alarm.PER_PASS)).fetchall() == []
    sweep(checkpoints)
    assert alarms(checkpoints) == told_once
    newer, ident = saved(checkpoints, scene.writer)  # another settings event: its publication is lost too
    later(checkpoints)
    sweep(checkpoints)
    sweep(checkpoints)
    assert alarms(checkpoints) == sorted([*told_once, (f"stale:{newer}", scene.admin.id)])
    assert publish(checkpoints, body(newer, ident))[0] == 200
    latest, last = saved(checkpoints, scene.writer)
    assert publish(checkpoints, body(latest, last))[0] == 200  # a normal save
    later(checkpoints)
    sweep(checkpoints)
    assert len(alarms(checkpoints)) == 2  # the publication ended the telling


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
    sweep(checkpoints)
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
    assert len(alarms(checkpoints)) == 2  # once per admin, settings event and cause
    assert publish(checkpoints, body(seq, event))[0] == 200
    assert set(alarms(checkpoints)) == both  # the repair tells nobody
    other = body(seq, event, separate_duties=True)
    assert publish(checkpoints, other) == MISMATCH
    every = sorted(both | {(f"disputed:{seq}", scene.admin.id), (f"disputed:{seq}", scene.writer.id)})
    assert alarms(checkpoints) == every  # another cause of the same event, which needs another repair
    assert publish(checkpoints, other) == MISMATCH
    assert publish(checkpoints, body(seq, event)) == MISMATCH
    later(checkpoints)
    sweep(checkpoints)
    assert alarms(checkpoints) == every  # never twice for the same cause


def test_constraints_that_are_not_the_events_tell_the_admins_at_once_and_dispute_nothing(
    checkpoints: Checkpoints,
) -> None:
    """The author publishes other constraints than the save names: refused with a reason of its own
    (`constraints_not_of_event`), the admins are told at once of the save without constraints, nothing is disputed,
    and the author's publication of the saved ones repairs it without a new save."""
    scene = checkpoints.scene
    seq, event = saved(checkpoints, scene.writer)
    refused = (409, {"error": "conflict", "detail": {"reason": constraints.NOT_OF_EVENT}})
    assert publish(checkpoints, body(seq, event, separate_duties=True)) == refused
    told_once = one_each(checkpoints, f"stale:{seq}", admins=1)
    assert alarms(checkpoints) == told_once
    assert state(checkpoints) == "stale"
    status, kept = publish(checkpoints, body(seq, event))
    assert (status, kept["current"], kept["disputed"]) == (200, True, False), kept
    assert state(checkpoints) == "current"
    assert alarms(checkpoints) == told_once


def test_an_agents_event_that_names_no_constraints_tells_the_admins_at_once(checkpoints: Checkpoints) -> None:
    """A publication for a settings event of the person's connected agent that names no digest of its constraints is
    refused (`settings_event_unbound`) and the admins are told at once of the save without constraints, once however
    often it is tried; the next save that names the digest is published and tells nobody."""
    scene = checkpoints.scene
    agent = stored_agent(checkpoints.outbox.hub, UUID(scene.writer.id))
    seq, event = settings_event(checkpoints, author=agent.agent_id, kind="agent", ref="")
    refused = (409, {"error": "conflict", "detail": {"reason": constraints.UNBOUND}})
    assert publish(checkpoints, body(seq, event)) == refused
    told_once = one_each(checkpoints, f"stale:{seq}", admins=1)
    assert alarms(checkpoints) == told_once  # at once, before the pass of the hub
    assert publish(checkpoints, body(seq, event)) == refused
    assert alarms(checkpoints) == told_once
    assert state(checkpoints) == "stale"
    later_seq, newer = settings_event(checkpoints, author=agent.agent_id, kind="agent")
    status, kept = publish(checkpoints, body(later_seq, newer))
    assert (status, kept["current"], kept["disputed"]) == (200, True, False), kept
    assert state(checkpoints) == "current"
    assert alarms(checkpoints) == told_once


def test_the_pass_tells_of_a_dispute_after_a_stale_notice_when_the_first_telling_was_lost(
    checkpoints: Checkpoints,
) -> None:
    """The hub stopped between the dispute's commit and its telling: its own pass tells of it, once."""
    seq, event = saved(checkpoints, checkpoints.scene.writer)
    later(checkpoints)
    sweep(checkpoints)
    stale = one_each(checkpoints, f"stale:{seq}", admins=1)
    assert alarms(checkpoints) == stale
    notification_signals.bind(None)  # what is queued from here on is lost
    assert publish(checkpoints, body(seq, event))[0] == 200
    assert publish(checkpoints, body(seq, event, separate_duties=True)) == MISMATCH
    notification_signals.bind(checkpoints.outbox.hub.app.state.hub)
    assert alarms(checkpoints) == stale
    later(checkpoints)
    sweep(checkpoints)
    both = sorted([*stale, *one_each(checkpoints, f"disputed:{seq}", admins=1)])
    assert alarms(checkpoints) == both
    sweep(checkpoints)
    assert alarms(checkpoints) == both


def test_what_no_admin_is_told_of(checkpoints: Checkpoints) -> None:
    """A workgroup without settings and publication, and a publication a newer save overtook."""
    ready(checkpoints)
    core_repo(checkpoints, keep=False)
    waits(checkpoints)
    assert shown(checkpoints)["detail"] == told("unpublished")
    later(checkpoints)
    sweep(checkpoints)
    older, event = saved(checkpoints, checkpoints.scene.writer)
    saved(checkpoints, checkpoints.scene.writer)
    assert publish(checkpoints, body(older, event)) == STALE
    sweep(checkpoints)
    assert alarms(checkpoints) == []


def test_a_refused_request_names_the_cause_and_its_repair(checkpoints: Checkpoints) -> None:
    """The settings are saved between the hand-over and the assessment: the request ends with the rule `merge_criteria`
    and, right behind it, the cause; the admins are told by the pass. The publication lets the hub order the same head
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
    sweep(checkpoints)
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
    sweep(checkpoints)
    assert alarms(checkpoints) == one_each(checkpoints, f"stale:{seq}")
    assert publish(checkpoints, body(seq, event))[0] == 200
    assert hub_pass(checkpoints) == 1


def test_the_causes_of_several_workgroups_are_read_at_once(checkpoints: Checkpoints) -> None:
    hub, wg, unknown = checkpoints.outbox.hub, UUID(str(checkpoints.scene.wg)), UUID(int=7)
    seq, _event = saved(checkpoints, checkpoints.scene.writer)
    with hub.pool.connection() as connection:
        found = constraints.causes(connection, [wg, unknown])
    assert (found[wg].state, found[wg].scope_seq) == ("stale", seq)
    assert found[wg].since is not None
    assert found[unknown] == constraints.NOTHING
    assert found[unknown].state == "unpublished"
    # a pass over pull requests without a link reads a workgroup's once: what it read already needs no connection
    assert unlinked._cause(cast(Any, None), wg, found) == "stale"


# ---------------------------------------------------------------------------------------------- the ordered merges


class Judging(Engine):
    """A decision engine that asks the hub's own check of the constraints (`constraints.KeptCriteria`) for each request,
    and refuses the pull requests of `also` for another rule as well."""

    def __init__(self, checkpoints: Checkpoints, also: tuple[int, ...] = ()) -> None:
        super().__init__()
        self.hub, self.also = checkpoints.outbox.hub, also
        self.during = self.judge

    def judge(self) -> None:
        with self.hub.pool.connection() as connection:
            reason = constraints.KeptCriteria(self.hub.clock)(connection, self.seen[-1])
        other = ("checks",) if self.seen[-1].number in self.also else ()
        self.refuse = (*(() if reason is None else (reason,)), *other)


def ordered(checkpoints: Checkpoints, number: int, actor: Any = None, *, key: str | None = None) -> str:
    """The merge of pull request `number` ordered by `actor` (the scene's admin) through the route; the request."""
    status, made = ask(checkpoints, actor or checkpoints.scene.admin, number, key)
    assert (status, made["state"]) == (200, "queued"), made
    checkpoints.outbox.hub.clock.advance(1)
    return str(made["id"])


def executed(checkpoints: Checkpoints, engine: Engine, writer: Writer) -> None:
    """The merge executor until it has nothing left to do (one request of a base per pass)."""
    hub = checkpoints.outbox.hub
    for _ in range(10):
        if executor.run_pass(hub.pool, hub.clock, assessor=engine, writer=writer) == 0:
            return
    pytest.fail("the executor never came to rest")


def ends(checkpoints: Checkpoints) -> dict[str, tuple[str, str | None]]:
    rows = checkpoints.outbox.desk.rows("SELECT id::text, state, reason FROM hub.merge_request")
    return {str(row[0]): (str(row[1]), row[2]) for row in rows}


def told_of(checkpoints: Checkpoints, request: str) -> list[str]:
    """The events the audit has of the request, in order."""
    rows = checkpoints.outbox.desk.rows(
        "SELECT detail ->> 'event' FROM hub.audit WHERE action = 'pr.merge_request' AND target_id = %s ORDER BY seq",
        request,
    )
    return [str(row[0]) for row in rows]


REFUSED = ("refused", "assessment_failed")


def test_an_ordered_merge_refused_only_for_stale_constraints_merges_by_itself_after_the_publication(
    checkpoints: Checkpoints,
) -> None:
    """Red before: the refusal was final, and the person had to order the merge again. Not taken up again: a request
    refused before the constraints stopped being current, one whose head moved, one of a closed pull request, one with
    another blocker, and an older one of a pull request ordered again since."""
    engine, writer, scene = Judging(checkpoints, also=(73,)), Writer(), checkpoints.scene
    merging_policy_configure(engine)
    for number in (70, 71, 72, 73, 74, 75):
        pull(checkpoints, number)
    assert publish(checkpoints, body())[0] == 200
    first, event = saved(checkpoints, scene.writer)
    early = ordered(checkpoints, 70)
    executed(checkpoints, engine, writer)
    set_pull(checkpoints, 70, head_sha="d" * 40)
    assert publish(checkpoints, body(first, event))[0] == 200
    sweep(checkpoints)
    assert ends(checkpoints) == {early: REFUSED}  # its head was another one then
    set_pull(checkpoints, 70, head_sha=HEAD)

    checkpoints.outbox.hub.clock.advance(5)
    seq, event = saved(checkpoints, scene.writer)
    plain, moved = ordered(checkpoints, 71, key="key-of-71"), ordered(checkpoints, 72)
    other, closed, older = ordered(checkpoints, 73), ordered(checkpoints, 75), ordered(checkpoints, 74)
    executed(checkpoints, engine, writer)
    newer = ordered(checkpoints, 74)
    executed(checkpoints, engine, writer)
    everyone = (early, plain, moved, other, closed, older, newer)
    assert ends(checkpoints) == dict.fromkeys(everyone, REFUSED)
    [(blockers,)] = checkpoints.outbox.desk.rows("SELECT blockers FROM hub.merge_request WHERE id = %s", plain)
    assert blockers == ["merge_criteria", BLOCKERS["stale"]]
    set_pull(checkpoints, 72, head_sha="d" * 40)
    set_pull(checkpoints, 75, state="closed")
    sweep(checkpoints)
    assert ends(checkpoints) == dict.fromkeys(everyone, REFUSED)  # nothing while the constraints are stale

    assert publish(checkpoints, body(seq, event))[0] == 200
    sweep(checkpoints)
    again = dict.fromkeys((plain, newer), ("queued", None))
    assert ends(checkpoints) == dict.fromkeys((early, moved, other, closed, older), REFUSED) | again
    assert told_of(checkpoints, plain) == ["queued", "claimed", "refused", "requeued"]
    assert checkpoints.outbox.desk.rows("SELECT held_since FROM hub.wg_merge_constraints_state") == [(None,)]
    assessed = len(engine.assessed)
    executed(checkpoints, engine, writer)
    assert sorted(call[0] for call in writer.calls) == sorted((plain, newer))
    assert len(engine.assessed) == assessed + 2  # judged again from the start
    merged = dict.fromkeys((plain, newer), ("merged", None))
    assert ends(checkpoints) == dict.fromkeys((early, moved, other, closed, older), REFUSED) | merged
    status, same = ask(checkpoints, scene.admin, 71, "key-of-71")
    assert (status, same["id"], same["state"]) == (200, plain, "merged")  # the client's one request


def test_a_merge_taken_up_again_passes_every_gate_anew(checkpoints: Checkpoints) -> None:
    """The grant that covered the order ended while the constraints were stale: nothing is merged on it."""
    engine, writer, scene = Judging(checkpoints), Writer(), checkpoints.scene
    merging_policy_configure(engine)
    pull(checkpoints, 76)
    status, covers = grant(checkpoints, scene.writer.id)
    assert status == 200, covers
    seq, event = saved(checkpoints, scene.writer)
    request = ordered(checkpoints, 76, scene.writer)
    executed(checkpoints, engine, writer)
    assert ends(checkpoints) == {request: REFUSED}
    assert scene.admin.browser.post(f"{grants_path(checkpoints)}/{covers['id']}/revoke", json={}).status_code == 200
    assert publish(checkpoints, body(seq, event))[0] == 200
    sweep(checkpoints)
    assert ends(checkpoints) == {request: ("queued", None)}
    executed(checkpoints, engine, writer)
    assert ends(checkpoints) == {request: ("refused", "grant_revoked")}
    assert writer.calls == []


def test_a_publication_during_the_assessment_refuses_nothing(checkpoints: Checkpoints) -> None:
    """The constraints become current between the assessment and its end: the request is assessed again instead of
    being refused for a cause that is gone, which no later publication would repair."""
    engine, writer = Judging(checkpoints), Writer()
    merging_policy_configure(engine)
    pull(checkpoints, 77)
    seq, event = saved(checkpoints, checkpoints.scene.writer)
    request = ordered(checkpoints, 77)

    def overtaken() -> None:
        engine.judge()
        if len(engine.assessed) == 1:
            assert publish(checkpoints, body(seq, event))[0] == 200

    engine.during = overtaken
    executed(checkpoints, engine, writer)
    assert ends(checkpoints) == {request: ("merged", None)}
    assert told_of(checkpoints, request) == ["queued", "claimed", "requeued", "claimed", "merged"]


def test_a_pass_takes_up_a_bounded_number_and_the_next_one_the_rest(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The place of the next page lies in the database, so it survives a restart; the waiting time for the hub's facts
    counts from the moment a request was taken up again, and an earlier wait for its base is over."""
    monkeypatch.setattr(resume, "PER_PASS", 1)
    engine, writer, hub = Judging(checkpoints), Writer(), checkpoints.outbox.hub
    merging_policy_configure(engine)
    seq, event = saved(checkpoints, checkpoints.scene.writer)
    requests_: list[str] = []
    for number in (78, 79):
        pull(checkpoints, number)
        requests_.append(ordered(checkpoints, number))
        executed(checkpoints, engine, writer)
    checkpoints.outbox.desk.execute("UPDATE hub.merge_request SET base_since = created_at")
    hub.clock.advance(3600)
    assert publish(checkpoints, body(seq, event))[0] == 200
    assert resume.take_up(hub.pool, hub.clock) == 1
    assert ends(checkpoints) == {requests_[0]: ("queued", None), requests_[1]: REFUSED}
    assert resume.take_up(hub.pool, hub.clock) == 1
    resume.take_up(hub.pool, hub.clock)
    assert ends(checkpoints) == dict.fromkeys(requests_, ("queued", None))
    assert checkpoints.outbox.desk.rows("SELECT held_since FROM hub.wg_merge_constraints_state") == [(None,)]
    with hub.pool.connection() as connection:
        row = connection.execute(f"SELECT {COLUMNS} FROM hub.merge_request WHERE id = %s", (requests_[0],)).fetchone()
        assert row is not None
        assert executor._within(connection, row, hub.clock())
        assert not executor._within(connection, row, hub.clock() + timedelta(seconds=executor.FACTS_WAIT_SECONDS))
    assert set(checkpoints.outbox.desk.rows("SELECT base_since FROM hub.merge_request")) == {(None,)}


def test_more_than_a_page_that_ended_at_one_instant_is_taken_up_once_each(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Five refusals of one instant and two later ones, two per pass: every one is looked at exactly once in the order
    of end and ID, and every one whose pull request did not move is queued again. The first page holds only requests
    that stay refused, so they lie in front of the next page."""
    monkeypatch.setattr(resume, "PER_PASS", 2)
    engine, writer, hub = Judging(checkpoints), Writer(), checkpoints.outbox.hub
    desk = checkpoints.outbox.desk
    merging_policy_configure(engine)
    seq, event = saved(checkpoints, checkpoints.scene.writer)
    numbers: dict[str, int] = {}
    for number in range(80, 87):
        if number > 84:
            hub.clock.advance(1)
        pull(checkpoints, number)
        numbers[ordered(checkpoints, number)] = number
        executed(checkpoints, engine, writer)
    made = list(numbers)
    assert ends(checkpoints) == dict.fromkeys(made, REFUSED)
    desk.execute(
        "UPDATE hub.merge_request SET ended_at = (SELECT max(ended_at) FROM hub.merge_request"
        " WHERE id = ANY(%s::uuid[])) WHERE id = ANY(%s::uuid[])",
        made[:5],
        made[:5],
    )
    order = [*sorted(made[:5], key=UUID), *made[5:]]
    moved, eligible = order[:2], order[2:]
    for request in moved:
        set_pull(checkpoints, numbers[request], head_sha="d" * 40)
    looked: list[str] = []
    resumed = resume._resume

    def looking(connection: Any, ident: UUID, *rest: Any) -> bool:
        looked.append(str(ident))
        return resumed(connection, ident, *rest)

    monkeypatch.setattr(resume, "_resume", looking)
    assert publish(checkpoints, body(seq, event))[0] == 200
    place = "SELECT held_since, held_id::text FROM hub.wg_merge_constraints_state"
    passes = []
    for _ in range(4):
        taken = resume.take_up(hub.pool, hub.clock)
        [(since, behind)] = desk.rows(place)
        assert (since is None) == (behind is None)
        passes.append((taken, behind))
    assert passes == [(0, order[1]), (2, order[3]), (2, order[5]), (1, None)]
    assert resume.take_up(hub.pool, hub.clock) == 0
    assert looked == order
    assert ends(checkpoints) == dict.fromkeys(moved, REFUSED) | dict.fromkeys(eligible, ("queued", None))
    assert [told_of(checkpoints, request).count("requeued") for request in order] == [0, 0, 1, 1, 1, 1, 1]


def test_the_index_of_the_refused_merges_holds_what_the_pass_reads() -> None:
    """`resume.HELD` and the predicate of the partial index are one rule, with the codes of `kept.BLOCKERS`."""
    name = "20261231214900_merge_request_held.sql"
    text = " ".join(Path(migrate.__file__).with_name("migrations").joinpath(name).read_text().split())
    assert f"WHERE {resume.HELD.replace('m.', '')};" in text
    assert all(f"'{code}'" in resume.HELD for code in BLOCKERS.values())
