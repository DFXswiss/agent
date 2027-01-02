"""U-HUB-merging (ADR-1316 D-7, ADR-1660 amendment of 2026-12-19): the hub keeps every workgroup's merge constraints
and applies them to its own merges, never weaker ones.

A person with `wg:write` (never a session, never a device: KONZEPT E-88) publishes the constraints of exactly the newest
`settings.workgroup` event of the workgroup scope the hub holds (`409 conflict` `settings_stale` otherwise); only the
event's author - the person or their own connected agent - sets its row, and other constraints for the same event
dispute the row (`constraints_mismatch`) until the next settings event; the publication is audited and its history kept.
The check behind the assessment's seam (`constraints.KeptCriteria`) refuses a request whose workgroup has no current
undisputed kept constraints, a protected base, passed verdicts or separate duties it cannot count, and checks or
approvals of exactly the pinned head that the hub's own fresh facts do not show.

Red on the old state: the hub kept no constraint at all and refused every merge with `merge_criteria`."""

from __future__ import annotations

import shutil
import threading
import time
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID

import psycopg
import pytest
from psycopg.types.json import Jsonb

from agent_hub.automerge.rules import checks
from agent_hub.crypto.ids import uuid7
from agent_hub.db import migrate
from agent_hub.db.migrate import run_migrate
from agent_hub.mergepolicy import constraints, engine, routes
from agent_hub.mergepolicy import kept as keptstate
from agent_hub.merging.policy import Pinned
from agent_hub.pulls import leftovers
from agent_hub.stream.publish import MemoryPublisher, set_publisher
from tests.platform.hub.agents.support import stored_agent
from tests.platform.hub.agents.test_own_identity_areas import admin_agent
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.contexts.support import NOT_CONTRACT, Checkpoints, error
from tests.platform.hub.credentials.support import Desk as CredentialDesk
from tests.platform.hub.device.support import Fleet
from tests.platform.hub.merging.support import HEAD, local_client, pull, repo_id, session_client
from tests.platform.hub.orgs.support import Actor
from tests.platform.hub.tasks.support import audit_rows

STALE = (409, {"error": "conflict", "detail": {"reason": "settings_stale"}})
MISMATCH = (409, {"error": "conflict", "detail": {"reason": "constraints_mismatch"}})
NOT_OF_EVENT = (409, {"error": "conflict", "detail": {"reason": "constraints_not_of_event"}})
DEFAULTS = {"passed_verdicts": 0, "verdict_profile": "review", "checks_green": False, "github_approvals": 0}


def path(checkpoints: Checkpoints) -> str:
    return f"/v1/workgroups/{checkpoints.scene.wg}/merge-constraints"


def body(seq: int = 0, event: str | None = None, **values: Any) -> dict[str, Any]:
    """A publication: the defaults of the settings unless `values` say otherwise (`merge_criteria` merged)."""
    criteria = {**DEFAULTS, **values.pop("merge_criteria", {})}
    return {
        "scope_seq": seq,
        "event_id": event,
        "merge_criteria": criteria,
        "separate_duties": False,
        "protected_branches": [],
        **values,
    }


def ref_of(payload: dict[str, Any]) -> str:
    """The signed `ref` of a settings event whose merge constraints are those of the publication `payload`."""
    criteria = payload["merge_criteria"]
    return constraints.reference(
        constraints.Constraints(
            criteria["passed_verdicts"],
            criteria["verdict_profile"],
            criteria["checks_green"],
            criteria["github_approvals"],
            payload["separate_duties"],
            tuple(payload["protected_branches"]),
        )
    )


def settings_event(
    checkpoints: Checkpoints,
    wg: str | None = None,
    *,
    author: Any = None,
    kind: str = "user",
    ahead_s: int = 0,
    ref: str | None = None,
) -> tuple[int, str]:
    """A `settings.workgroup` event of the workgroup scope as the hub holds it, numbered next and signed now, so
    after every earlier one, or `ahead_s` seconds from now; `(scope_seq, ID)`. The hub reads only its number, kind,
    ID, signed time, author and `ref` (the body is sealed): the scene's writer, or `author` of `kind`; `ref` as given,
    else none for a person's event and the digest of the default constraints (`body()`) for any other author's."""
    desk = checkpoints.outbox.desk
    scope, event = wg or desk.wg, uuid7()
    if ref is None:
        ref = "" if kind == "user" else ref_of(body())
    desk.execute(
        "INSERT INTO hub.event (scope_id, scope_seq, id, scope, org_id, wg_id, author_id, author_kind, kind, ref,"
        " epoch, ts, lh, header_text, ct, sig, size, received_at) SELECT %s, COALESCE(max(scope_seq), 0) + 1, %s,"
        " 'wg', %s,"
        " %s, %s, %s, 'settings.workgroup', %s, 1, clock_timestamp() + make_interval(secs => %s), 0, '', '', %s, 0,"
        " clock_timestamp() FROM hub.event"
        " WHERE scope_id = %s",
        scope,
        event,
        desk.org,
        scope,
        author or checkpoints.scene.writer.id,
        kind,
        ref,
        ahead_s,
        bytes(64),
        scope,
    )
    [(seq,)] = desk.rows("SELECT scope_seq FROM hub.event WHERE id = %s", event)
    return int(seq), str(event)


def publish(checkpoints: Checkpoints, payload: dict[str, Any], actor: Any = None, **options: Any) -> tuple[int, Any]:
    client = (actor or checkpoints.scene.writer).browser if not hasattr(actor, "put") else actor
    return error(client.put(path(checkpoints), json=payload, **options))


# ---------------------------------------------------------------------------------------------- publication


def test_a_workgroup_without_settings_publishes_the_defaults_and_reads_them(checkpoints: Checkpoints) -> None:
    scene_, desk = checkpoints.scene, checkpoints.outbox.desk
    empty = {"constraints": None, "newest_seq": 0, "state": "unpublished"}
    assert error(scene_.reader.browser.get(path(checkpoints))) == (200, empty)
    status, kept = publish(checkpoints, body())
    assert status == 200, kept
    assert kept == {
        **body(),
        "published_kind": "user",
        "published_by": scene_.writer.id,
        "published_at": kept["published_at"],
        "current": True,
        "disputed": False,
    }
    listed = {"constraints": kept, "newest_seq": 0, "state": "current"}
    assert error(scene_.reader.browser.get(path(checkpoints))) == (200, listed)
    assert publish(checkpoints, body()) == (200, kept)  # the same again changes nothing
    rows = audit_rows(desk, constraints.AUDIT)
    assert [(row[0], str(row[1]), row[2], row[3]) for row in rows] == [
        (
            "user",
            scene_.writer.id,
            str(scene_.wg),
            {**DEFAULTS, "scope_seq": 0, "separate_duties": False, "protected_count": 0},
        )
    ]


def test_only_the_newest_settings_event_is_kept(checkpoints: Checkpoints) -> None:
    scene_, desk = checkpoints.scene, checkpoints.outbox.desk
    first, event = settings_event(checkpoints)
    assert publish(checkpoints, body()) == STALE  # the workgroup has a settings event now
    assert publish(checkpoints, body(first, str(uuid7()))) == STALE  # another event of that number
    assert publish(checkpoints, body(first + 7, event)) == STALE
    strict = body(
        first,
        event,
        merge_criteria={"passed_verdicts": 2, "verdict_profile": "audit", "checks_green": True, "github_approvals": 1},
        separate_duties=True,
        protected_branches=["main", "release/*"],
    )
    status, kept = publish(checkpoints, strict)
    assert (status, kept["scope_seq"], kept["event_id"], kept["current"]) == (200, first, event, True), kept
    assert kept["merge_criteria"] == strict["merge_criteria"]
    assert kept["protected_branches"] == ["main", "release/*"]
    assert publish(checkpoints, {**strict, "separate_duties": False}) == MISMATCH  # disputes the kept row
    assert publish(checkpoints, strict) == MISMATCH  # disputed: not even the first values are kept again
    assert publish(checkpoints, {**strict, "protected_branches": ["main"]}) == MISMATCH
    listed = error(scene_.reader.browser.get(path(checkpoints)))[1]
    assert (listed["constraints"]["current"], listed["constraints"]["disputed"]) == (True, True)
    later, newer = settings_event(checkpoints)
    listed = error(scene_.reader.browser.get(path(checkpoints)))[1]
    assert (listed["newest_seq"], listed["constraints"]["current"]) == (later, False)
    assert publish(checkpoints, strict) == STALE  # the older event once a newer one exists
    status, weaker = publish(checkpoints, body(later, newer))
    assert (status, weaker["current"], weaker["disputed"], weaker["merge_criteria"]) == (200, True, False, DEFAULTS)
    # the overwritten publication and the dispute stay in the history (E-66)
    [(kept_before,)] = desk.rows(
        "SELECT count(*) FROM hub.row_history WHERE position('wg_merge_constraints' in table_name) > 0"
        " AND sel_kind = 'wg' AND sel_id = %s",
        scene_.wg,
    )
    assert kept_before == 2
    rows = audit_rows(desk, constraints.AUDIT)
    found = [(row[3]["scope_seq"], row[3].get("disputed")) for row in rows]
    assert found == [(first, None), (first, True), (later, None)]


def test_only_a_writer_publishes_never_a_session(checkpoints: Checkpoints) -> None:
    scene_, desk = checkpoints.scene, checkpoints.outbox.desk
    assert publish(checkpoints, body(), scene_.reader) == (403, {"error": "forbidden"})
    agent = session_client(checkpoints, scene_.writer.id)
    assert publish(checkpoints, body(), agent) == (403, {"error": "mode_needs_instruction"})
    outside = f"/v1/workgroups/{uuid7()}/merge-constraints"
    assert error(scene_.writer.browser.put(outside, json=body()))[0] == 404
    assert error(scene_.writer.browser.get(outside))[0] == 404
    missing = publish(checkpoints, body(3, None))
    assert missing == (400, {"error": "request_invalid", "detail": {"pointers": ["/event_id"]}})
    seq, event = settings_event(checkpoints)
    lone = publish(checkpoints, body(0, event))
    assert lone == (400, {"error": "request_invalid", "detail": {"pointers": ["/event_id"]}})
    for wrong in (
        {**body(seq, event), "protected_branches": ["main branch"]},
        {**body(seq, event), "merge_criteria": {"passed_verdicts": 1}},
        {**body(seq, event), "extra": 1},
        {**body(seq, event), "scope_seq": -1},
    ):
        assert publish(checkpoints, wrong, extensions=NOT_CONTRACT)[0] == 400
    assert desk.rows("SELECT count(*) FROM hub.wg_merge_constraints") == [(0,)]


def test_no_device_publishes_them(checkpoints: Checkpoints) -> None:
    """KONZEPT E-88, ADR-1316: a device coordinates nothing, so the hub has no device route for the constraints; a
    workgroup no person published has no kept row, and its finished links wait `constraints_unjudged` (WP-29a)."""
    desk = checkpoints.outbox.desk
    pull(checkpoints, 59)
    pinned = request(checkpoints, 59)
    seq, event = settings_event(checkpoints)
    route = f"/v1/device/workgroups/{checkpoints.scene.wg}/merge-constraints"
    status = checkpoints.client().put(route, json=body(seq, event), extensions=NOT_CONTRACT).status_code
    assert status in (404, 405)
    assert desk.rows("SELECT count(*) FROM hub.wg_merge_constraints") == [(0,)]
    assert check(checkpoints, pinned) == constraints.CRITERIA
    with checkpoints.outbox.hub.pool.connection() as connection:
        assert constraints.judged(connection, [UUID(str(checkpoints.scene.wg))]) == set()


STRICT = {"passed_verdicts": 0, "verdict_profile": "review", "checks_green": True, "github_approvals": 2}


def test_weaker_values_never_merge(checkpoints: Checkpoints) -> None:
    """D-7 never weaker: a person who did not write the settings sets nothing for them, and once the author's values
    are kept, that person's weaker values dispute them: the hub refuses the workgroup's merges until the next settings
    event and never merges on the weaker values."""
    scene_, desk = checkpoints.scene, checkpoints.outbox.desk
    other = scene_.admin  # a writer of the workgroup who did not write the event
    pull(checkpoints, 60)
    pinned = request(checkpoints, 60)
    seq, event = settings_event(checkpoints)  # written by the writer
    not_author = (409, {"error": "conflict", "detail": {"reason": constraints.NOT_AUTHOR}})
    assert publish(checkpoints, body(seq, event), other) == not_author  # the weaker values first: never kept
    assert check(checkpoints, pinned) == constraints.CRITERIA
    status, kept = publish(checkpoints, body(seq, event, merge_criteria=STRICT))
    assert (status, kept["published_kind"], kept["published_by"]) == (200, "user", scene_.writer.id), kept
    assert check(checkpoints, pinned) == constraints.UNREAD  # the strict criteria, on facts the hub does not have
    assert publish(checkpoints, body(seq, event), other) == MISMATCH  # the weaker values dispute the author's
    assert check(checkpoints, pinned) == constraints.CRITERIA  # refused, never merged on the weaker values
    assert publish(checkpoints, body(seq, event, merge_criteria=STRICT)) == MISMATCH  # not even the author's again
    assert check(checkpoints, pinned) == constraints.CRITERIA
    [ok, refused] = desk.rows(
        "SELECT result, actor_kind, detail FROM hub.audit WHERE action = %s ORDER BY seq", constraints.AUDIT
    )
    assert (ok[0], ok[1], ok[2]["checks_green"]) == ("ok", "user", True)
    assert (refused[0], refused[1], refused[2]["disputed"]) == ("rejected", "user", True)
    assert refused[2]["checks_green"] is False  # the disputing publication's values
    # the next save of the settings: its author's publication is kept and judged again
    later, newer = settings_event(checkpoints)
    status, kept = publish(checkpoints, body(later, newer, merge_criteria=STRICT))
    assert (status, kept["disputed"], kept["published_by"]) == (200, False, scene_.writer.id), kept
    assert check(checkpoints, pinned) == constraints.UNREAD


def test_a_person_who_did_not_write_the_settings_sets_nothing(checkpoints: Checkpoints) -> None:
    """Only the author of the newest settings event sets its row: another writer's publication without a kept row is
    `not_settings_author`, the same values confirm a kept row, and other values dispute it and refuse the merges."""
    scene_, desk = checkpoints.scene, checkpoints.outbox.desk
    other = scene_.admin  # a writer of the workgroup who did not write the event
    pull(checkpoints, 62)
    pinned = request(checkpoints, 62)
    seq, event = settings_event(checkpoints)
    not_author = (409, {"error": "conflict", "detail": {"reason": constraints.NOT_AUTHOR}})
    assert publish(checkpoints, body(seq, event), other) == not_author
    assert desk.rows("SELECT count(*) FROM hub.wg_merge_constraints") == [(0,)]
    status, kept = publish(checkpoints, body(seq, event, merge_criteria=STRICT))
    assert status == 200, kept
    assert publish(checkpoints, body(seq, event, merge_criteria=STRICT), other) == (200, kept)  # confirms
    assert publish(checkpoints, body(seq, event), other) == MISMATCH  # different values: disputed
    assert check(checkpoints, pinned) == constraints.CRITERIA
    [(disputed,)] = desk.rows("SELECT disputed_at IS NOT NULL FROM hub.wg_merge_constraints")
    assert disputed is True
    actors = [str(row[1]) for row in audit_rows(desk, constraints.AUDIT)]
    assert actors == [scene_.writer.id, other.id]


@pytest.fixture
def live() -> Iterator[MemoryPublisher]:
    """Every frame the hub publishes to open pages, recorded."""
    recorder = MemoryPublisher()
    previous = set_publisher(recorder)
    yield recorder
    set_publisher(previous)


def test_every_change_of_what_is_kept_reaches_the_open_pages(checkpoints: Checkpoints, live: MemoryPublisher) -> None:
    """A publication that sets or disputes the constraints tells the readers of the workgroup once, by the frame
    `merge_constraints`; one that changes nothing, or is refused, tells nothing."""
    scene_ = checkpoints.scene

    def told() -> int:
        """The frames since the last call, each for this workgroup's readers alone and without any content."""
        frames = [item for item in live.items() if item.frame == constraints.FRAME]
        live.clear()
        for item in frames:
            assert (item.audience.kind, str(item.audience.id)) == ("org", str(scene_.org))
            assert str(item.wg_id) == str(scene_.wg)
            assert item.data == {"org_id": str(scene_.org), "wg_id": str(scene_.wg)}
        return len(frames)

    assert publish(checkpoints, body())[0] == 200
    assert told() == 1
    assert publish(checkpoints, body())[0] == 200  # unchanged
    seq, event = settings_event(checkpoints)
    assert publish(checkpoints, body()) == STALE
    assert publish(checkpoints, body(seq, event), scene_.admin)[0] == 409  # not the author
    assert publish(checkpoints, body(seq, event), scene_.reader)[0] == 403
    assert told() == 0
    assert publish(checkpoints, body(seq, event))[0] == 200
    assert told() == 1
    assert publish(checkpoints, body(seq, event, separate_duties=True)) == MISMATCH  # disputed now
    assert told() == 1
    assert publish(checkpoints, body(seq, event)) == MISMATCH  # disputed already
    assert told() == 0


def state(checkpoints: Checkpoints) -> str:
    """The `state` the hub answers for the scene's workgroup."""
    status, listed = error(checkpoints.scene.reader.browser.get(path(checkpoints)))
    assert status == 200, listed
    return str(listed["state"])


def connected_agent(checkpoints: Checkpoints) -> Actor:
    """The scene admin's connected agent with an identity of its own, paired and confirmed through the hub's routes."""
    scene = checkpoints.scene
    desk = CredentialDesk(scene.world, Fleet(scene.world), scene)
    desk.ck(scene.admin, 1)
    return admin_agent(desk).actor


def in_session(checkpoints: Checkpoints, agent: Any, *, profile: str | None = None) -> None:
    """The agent's pairing belongs to a new session, whose task has the built-in profile `profile`."""
    desk = checkpoints.outbox.desk
    task, session = checkpoints.outbox.session()
    if profile is not None:
        desk.execute(
            "UPDATE hub.task SET agent_profile = %s WHERE id = %s",
            Jsonb({"name": profile, "operations": [], "reads": "all"}),
            task,
        )
    desk.execute(
        "UPDATE hub.agent SET session_id = %s, device_id = %s, device_sig = %s WHERE id = %s",
        session,
        checkpoints.outbox.device.id,
        bytes(64),
        agent.agent_id,
    )


@pytest.mark.parametrize("saved_by", ["person", "agent"])
def test_a_save_by_the_persons_connected_agent_takes_effect_like_their_own(
    checkpoints: Checkpoints, saved_by: str
) -> None:
    """One save - the settings event and its publication, both through the hub's routes - once by the person and once by
    their connected agent, which signs the event under its own ID: the hub keeps the same constraints and judges the
    same merge the same way. Red on the old state for the agent: `409` `not_settings_author`, and every merge of the
    workgroup refused `merge_criteria`."""
    scene_, desk = checkpoints.scene, checkpoints.outbox.desk
    person = scene_.admin
    pull(checkpoints, 63)
    pinned = request(checkpoints, 63)
    assert publish(checkpoints, body(), person)[0] == 200  # the state before the save: the defaults
    actor = person if saved_by == "person" else connected_agent(checkpoints)
    event = scene_.wg_event(actor, ref=ref_of(body(merge_criteria=STRICT, protected_branches=["main"])))
    stored = scene_.post(actor, event)
    assert stored.status_code == 200, stored.text
    [(seq, ident, kind)] = desk.rows(
        "SELECT scope_seq, id::text, author_kind FROM hub.event WHERE scope_id = %s AND kind = 'settings.workgroup'",
        scene_.wg,
    )
    assert kind == ("user" if saved_by == "person" else "agent")
    assert state(checkpoints) == "stale"
    assert check(checkpoints, pinned) == constraints.CRITERIA
    strict = body(int(seq), ident, merge_criteria=STRICT, protected_branches=["main"])
    status, kept = publish(checkpoints, strict, actor)
    assert status == 200, kept
    assert {key: kept[key] for key in strict} == strict
    assert (kept["published_kind"], kept["published_by"]) == ("user", person.id)
    assert (kept["current"], kept["disputed"], state(checkpoints)) == (True, False, "current")
    assert check(checkpoints, pinned) == constraints.UNREAD  # judged on the strict values, not refused for the save
    facts(checkpoints, 63, approvals=2)
    assert check(checkpoints, pinned) == constraints.NOT_GREEN
    run(checkpoints, "check_run", "lint", "completed", "success")
    facts(checkpoints, 63, approvals=2)
    assert check(checkpoints, pinned) is None
    # the values are bound to the event, whoever of the two sends them
    assert publish(checkpoints, strict, person) == (200, kept)
    assert publish(checkpoints, body(int(seq), ident), person) == MISMATCH
    assert state(checkpoints) == "disputed"


def test_the_agents_save_is_published_again_later_by_either(checkpoints: Checkpoints) -> None:
    """The repair needs no new settings event: the person publishes what their connected agent saved, and the agent what
    the person saved, also after the agent was disconnected."""
    scene_, desk = checkpoints.scene, checkpoints.outbox.desk
    agent = stored_agent(checkpoints.outbox.hub, UUID(scene_.writer.id))
    seq, event = settings_event(checkpoints, author=agent.agent_id, kind="agent")
    assert state(checkpoints) == "stale"
    assert publish(checkpoints, body(seq, event))[0] == 200  # the person themselves
    seq, event = settings_event(checkpoints)
    assert publish(checkpoints, body(seq, event), local_client(checkpoints, scene_.writer.id))[0] == 200
    seq, event = settings_event(checkpoints, author=agent.agent_id, kind="agent")
    desk.execute(
        "UPDATE hub.agent SET state = 'revoked', revoked_at = now(), bundle_ct = NULL WHERE id = %s", agent.agent_id
    )
    assert publish(checkpoints, body(seq, event))[0] == 200
    assert state(checkpoints) == "current"


def test_the_digest_of_the_constraints_is_the_one_every_client_builds() -> None:
    """`constraints.reference` on fixed values: the tool's and the web client's tests hold the same two digests."""
    assert ref_of(body()) == "mc1:deb6065397e7c59616ac33c47ccc317306d2e42b2816c1fdaf3929745c52276b"
    strict = body(
        merge_criteria={"passed_verdicts": 1, "checks_green": True, "github_approvals": 2},
        separate_duties=True,
        protected_branches=["main", "release/*"],
    )
    assert ref_of(strict) == "mc1:f7fc62578af52012121bbdb733faee5c2e9db03a6c40252aafb38b6a73a6b4cd"


@pytest.mark.parametrize("saved_by", ["person", "agent"])
def test_the_hub_sets_only_the_constraints_the_settings_event_names(checkpoints: Checkpoints, saved_by: str) -> None:
    """A settings event names the digest of its merge constraints in its signed header, sent through the hub's route
    of the events by the person or by their connected agent. A publication with other constraints than those - weaker
    ones, or the patterns in another order - sets nothing for the event and is `constraints_not_of_event`, a reason
    of its own beside the dispute's `constraints_mismatch`: no kept row, nothing disputed, the state stays `stale`,
    the merges stay refused `merge_criteria` and the admins are told. The publication with exactly those is kept
    after it, which no dispute would allow. Red without the comparison: the first publication, whatever it holds, is
    kept and judged."""
    scene_, desk = checkpoints.scene, checkpoints.outbox.desk
    person = scene_.admin
    pull(checkpoints, 66)
    pinned = request(checkpoints, 66)
    actor = person if saved_by == "person" else connected_agent(checkpoints)
    named = body(merge_criteria=STRICT, protected_branches=["main", "release/*"])
    stored = scene_.post(actor, scene_.wg_event(actor, ref=ref_of(named)))
    assert stored.status_code == 200, stored.text
    [(seq, ident)] = desk.rows(
        "SELECT scope_seq, id::text FROM hub.event WHERE scope_id = %s AND kind = 'settings.workgroup'", scene_.wg
    )
    for other in (body(), body(merge_criteria=STRICT, protected_branches=["release/*", "main"])):
        for publisher in (actor, person):
            assert publish(checkpoints, {**other, "scope_seq": int(seq), "event_id": ident}, publisher) == NOT_OF_EVENT
    assert constraints.NOT_OF_EVENT in routes.ALARMS
    assert desk.rows("SELECT count(*) FROM hub.wg_merge_constraints") == [(0,)]
    assert state(checkpoints) == "stale"
    assert check(checkpoints, pinned) == constraints.CRITERIA
    status, kept = publish(checkpoints, {**named, "scope_seq": int(seq), "event_id": ident}, actor)
    assert status == 200, kept
    assert (kept["merge_criteria"], kept["protected_branches"]) == (STRICT, ["main", "release/*"])
    assert (kept["current"], kept["disputed"], state(checkpoints)) == (True, False, "current")


def test_an_agents_event_that_names_no_constraints_sets_nothing_and_kept_ones_stay(checkpoints: Checkpoints) -> None:
    """A settings event of the person's connected agent without the digest of its constraints, stored before the hub
    asked an agent's event for one (`agent_hub.events.store`, check 6b): no publication sets its row
    (`settings_event_unbound`, a reason of its own: the author is the right one, and the repair is a new save),
    neither the person's nor the agent's, and the next save that names the digest is kept.
    Constraints the hub kept for such an event before stay as they are: the same publication confirms them, the
    state stays `current` and the merge is judged on them."""
    scene_, desk = checkpoints.scene, checkpoints.outbox.desk
    pull(checkpoints, 67)
    pinned = request(checkpoints, 67)
    agent = stored_agent(checkpoints.outbox.hub, UUID(scene_.writer.id))
    unbound = (409, {"error": "conflict", "detail": {"reason": "settings_event_unbound"}})
    seq, event = settings_event(checkpoints, author=agent.agent_id, kind="agent", ref="")
    for publisher in (None, local_client(checkpoints, scene_.writer.id)):
        assert publish(checkpoints, body(seq, event), publisher) == unbound
    assert constraints.UNBOUND in routes.ALARMS
    assert desk.rows("SELECT count(*) FROM hub.wg_merge_constraints") == [(0,)]
    assert state(checkpoints) == "stale"
    later, newer = settings_event(checkpoints, author=agent.agent_id, kind="agent")
    assert publish(checkpoints, body(later, newer))[0] == 200
    assert state(checkpoints) == "current"
    # kept before: the row of an agent's event without the digest, as the hub set it until now
    seq, event = settings_event(checkpoints, author=agent.agent_id, kind="agent", ref="")
    desk.execute(
        "UPDATE hub.wg_merge_constraints SET scope_seq = %s, event_id = %s WHERE wg_id = %s", seq, event, scene_.wg
    )
    assert state(checkpoints) == "current"
    status, kept = publish(checkpoints, body(seq, event))
    assert (status, kept["current"], kept["disputed"]) == (200, True, False), kept
    assert state(checkpoints) == "current"
    assert check(checkpoints, pinned) is None


@pytest.mark.parametrize("saved_again_by", ["another_writer", "the_author"])
def test_an_agents_event_that_names_no_constraints_is_repaired_by_a_fresh_save_of_either(
    checkpoints: Checkpoints, saved_again_by: str
) -> None:
    """Both senders of a publication for such an event: another writer is answered `not_settings_author`, and the
    person whose agent saved it, or that agent, `settings_event_unbound`, so publishing by the author sets nothing
    either. A fresh save of either of them, published by its own author, is kept: the step their texts name."""
    scene_ = checkpoints.scene
    agent = stored_agent(checkpoints.outbox.hub, UUID(scene_.writer.id))
    seq, event = settings_event(checkpoints, author=agent.agent_id, kind="agent", ref="")
    not_author = (409, {"error": "conflict", "detail": {"reason": constraints.NOT_AUTHOR}})
    unbound = (409, {"error": "conflict", "detail": {"reason": constraints.UNBOUND}})
    assert publish(checkpoints, body(seq, event), scene_.admin) == not_author
    for author in (None, local_client(checkpoints, scene_.writer.id)):
        assert publish(checkpoints, body(seq, event), author) == unbound
    assert checkpoints.outbox.desk.rows("SELECT count(*) FROM hub.wg_merge_constraints") == [(0,)]
    assert state(checkpoints) == "stale"
    saver = scene_.admin if saved_again_by == "another_writer" else scene_.writer
    later, newer = settings_event(checkpoints, author=saver.id)
    status, kept = publish(checkpoints, body(later, newer), saver)
    assert (status, kept["current"], kept["disputed"]) == (200, True, False), kept
    assert state(checkpoints) == "current"


@pytest.mark.parametrize("author", ["another_persons_agent", "sessions_agent", "unknown_agent", "device"])
def test_an_event_of_no_connected_agent_of_the_person_is_not_theirs(checkpoints: Checkpoints, author: str) -> None:
    """The hub's own rows decide whose agent wrote the settings: an agent of another person, an agent of a session (a
    session never publishes, so what it wrote is not published for it either), an agent the hub does not know and any
    other kind of author set nothing."""
    scene_, hub = checkpoints.scene, checkpoints.outbox.hub
    ident: Any = uuid7()
    if author == "another_persons_agent":
        ident = stored_agent(hub, UUID(scene_.admin.id)).agent_id
    elif author == "sessions_agent":
        agent = stored_agent(hub, UUID(scene_.writer.id))
        in_session(checkpoints, agent)
        ident = agent.agent_id
    seq, event = settings_event(checkpoints, author=ident, kind="device" if author == "device" else "agent")
    not_author = (409, {"error": "conflict", "detail": {"reason": constraints.NOT_AUTHOR}})
    assert publish(checkpoints, body(seq, event)) == not_author
    assert publish(checkpoints, body(seq, event), local_client(checkpoints, scene_.writer.id)) == not_author
    assert checkpoints.outbox.desk.rows("SELECT count(*) FROM hub.wg_merge_constraints") == [(0,)]
    assert state(checkpoints) == "stale"


def test_the_hosted_orchestrator_saves_for_its_person(checkpoints: Checkpoints) -> None:
    """The person's hosted orchestrator acts for them (ADR-1528): it is no session's agent here either."""
    scene_ = checkpoints.scene
    agent = stored_agent(checkpoints.outbox.hub, UUID(scene_.writer.id))
    in_session(checkpoints, agent, profile="orchestrator")
    seq, event = settings_event(checkpoints, author=agent.agent_id, kind="agent")
    assert publish(checkpoints, body(seq, event))[0] == 200


EVENT = (
    "INSERT INTO hub.event (scope_id, scope_seq, id, scope, org_id, wg_id, author_id, author_kind, kind, ref, epoch,"
    " ts, lh, header_text, ct, sig, size, received_at) VALUES (%(wg)s, %(seq)s, %(id)s, 'wg', %(wg)s, %(wg)s, %(wg)s,"
    " 'user', %(kind)s, '', 1, %(ts)s, 0, '', '', %(sig)s, 0, %(at)s)"
)
KEPT = (
    "INSERT INTO hub.wg_merge_constraints (wg_id, org_id, scope_seq, event_id, passed_verdicts, verdict_profile,"
    " checks_green, github_approvals, separate_duties, protected_branches, published_kind, published_by, published_at,"
    " disputed_at) VALUES (%(wg)s, %(wg)s, %(seq)s, %(id)s, 0, 'review', false, 0, false, '{}', 'user', %(wg)s, %(at)s,"
    " %(disputed)s) ON CONFLICT (wg_id) DO UPDATE SET scope_seq = EXCLUDED.scope_seq, event_id = EXCLUDED.event_id,"
    " published_at = EXCLUDED.published_at, disputed_at = EXCLUDED.disputed_at"
)
STORED = "SELECT state, newest_seq, since, told_seq, held_since FROM hub.wg_merge_constraints_state WHERE wg_id = %s"
AT = datetime(2026, 12, 31, 9, 0, tzinfo=UTC)
EPOCH = datetime(1970, 1, 1, tzinfo=UTC)


def took(
    run: Callable[..., Any],
    wg: UUID,
    seq: int,
    minute: int,
    kind: str = "settings.workgroup",
    *,
    signed: float | None = None,
    ident: UUID | None = None,
) -> UUID:
    """The hub takes an event of the workgroup scope `minute` minutes after `AT`, signed then or at the minute
    `signed`; its ID."""
    at, event = AT + timedelta(minutes=minute), ident or UUID(str(uuid7()))
    ts = at if signed is None else AT + timedelta(minutes=signed)
    run(EVENT, {"wg": wg, "seq": seq, "id": event, "kind": kind, "at": at, "ts": ts, "sig": bytes(64)})
    return event


def kept_for(run: Callable[..., Any], wg: UUID, seq: int, minute: int, *, disputed: int | None = None) -> None:
    """The constraints of the settings event `seq` are kept, and disputed at the minute `disputed`."""
    values = {"wg": wg, "seq": seq, "id": UUID(str(uuid7())) if seq else None, "at": AT + timedelta(minutes=minute)}
    run(KEPT, {**values, "disputed": None if disputed is None else AT + timedelta(minutes=disputed)})


@pytest.mark.parametrize("first", ["event", "kept"])
@pytest.mark.parametrize(
    ("kept", "newest", "disputed", "expected"),
    [
        (None, 4, False, "stale"),
        (0, None, False, "current"),
        (0, None, True, "disputed"),
        (0, 4, False, "stale"),
        (4, 4, False, "current"),
        (4, 4, True, "disputed"),
        (4, 5, True, "stale"),  # a dispute ends with the next settings event
    ],
)
def test_the_state_lies_stored_whichever_change_comes_first(
    owner: psycopg.Connection[Any], kept: int | None, newest: int | None, *, disputed: bool, expected: str, first: str
) -> None:
    """KONZEPT E-101: the row follows the settings events and the kept constraints in their own transactions, in either
    order, as the hub's own code, the previous one or a restore writes them."""
    wg = UUID(str(uuid7()))

    def event() -> None:
        if newest is not None:
            took(owner.execute, wg, newest, 1)
        took(owner.execute, wg, 9, 2, kind="prompt")  # no settings: moves nothing

    def constraints_() -> None:
        if kept is not None:
            kept_for(owner.execute, wg, kept, 3, disputed=4 if disputed else None)

    for change in (event, constraints_) if first == "event" else (constraints_, event):
        change()
    [row] = owner.execute(STORED, (wg,)).fetchall()
    assert (row[0], row[1], row[3]) == (expected, max(kept or 0, newest or 0), None)
    assert expected in keptstate.STATES


def test_the_stored_state_keeps_since_when_merges_may_have_been_refused(owner: psycopg.Connection[Any]) -> None:
    """`since` starts with every settings event and change of the state, `held_since` with the first moment the
    constraints stopped being current, and only what takes the refused merges up again ends it."""
    wg = UUID(str(uuid7()))

    def stored() -> tuple[Any, ...]:
        [row] = owner.execute(STORED, (wg,)).fetchall()
        return (*row[:3], row[4])

    def at(minute: int) -> datetime:
        return AT + timedelta(minutes=minute)

    kept_for(owner.execute, wg, 0, 0)
    assert stored() == ("current", 0, at(0), EPOCH)  # never current before: every refusal counts
    owner.execute("UPDATE hub.wg_merge_constraints_state SET held_since = NULL WHERE wg_id = %s", (wg,))
    took(owner.execute, wg, 2, 1)
    assert stored() == ("stale", 2, at(1), at(1))
    took(owner.execute, wg, 3, 2)
    assert stored() == ("stale", 3, at(2), at(1))
    kept_for(owner.execute, wg, 2, 3)  # of an older event
    assert stored() == ("stale", 3, at(2), at(1))
    kept_for(owner.execute, wg, 3, 4)
    assert stored() == ("current", 3, at(4), at(1))
    kept_for(owner.execute, wg, 3, 4, disputed=5)
    assert stored() == ("disputed", 3, at(5), at(1))


def test_the_place_of_the_refused_merges_keeps_its_request_only_with_its_time(
    owner: psycopg.Connection[Any],
) -> None:
    """`held_id` belongs to `held_since`: a settings event, a publication and a dispute keep both while merges are to be
    taken up again, and a time they set anew names no request, whatever ID was left beside none."""
    wg, request_ = UUID(str(uuid7())), UUID(str(uuid7()))
    place = "UPDATE hub.wg_merge_constraints_state SET held_since = %s, held_id = %s WHERE wg_id = %s"

    def held() -> tuple[Any, ...]:
        row = owner.execute(
            "SELECT state, held_since, held_id FROM hub.wg_merge_constraints_state WHERE wg_id = %s", (wg,)
        ).fetchone()
        assert row is not None
        return tuple(row)

    took(owner.execute, wg, 1, 1)
    assert held() == ("stale", EPOCH, None)
    kept_for(owner.execute, wg, 1, 2)
    owner.execute(place, (AT, request_, wg))
    kept_for(owner.execute, wg, 1, 2, disputed=3)
    assert held() == ("disputed", AT, request_)
    took(owner.execute, wg, 2, 4)
    assert held() == ("stale", AT, request_)
    kept_for(owner.execute, wg, 2, 5)
    assert held() == ("current", AT, request_)
    owner.execute(place, (None, request_, wg))
    kept_for(owner.execute, wg, 2, 5, disputed=6)
    assert held() == ("disputed", AT + timedelta(minutes=6), None)
    kept_for(owner.execute, wg, 2, 7)
    owner.execute(place, (None, request_, wg))
    took(owner.execute, wg, 3, 8)
    assert held() == ("stale", AT + timedelta(minutes=8), None)


def test_the_existing_workgroups_get_their_state_with_the_migration(hub_db: HubDatabase, tmp_path: Path) -> None:
    """MIG-01 for migration `20261231214800_merge_constraints_state`: on the schema before it, a workgroup of every
    kind; afterwards each has the state the triggers would have stored, one without settings and publication no row."""
    name = "20261231214800_merge_constraints_state"
    source = Path(migrate.__file__).with_name("migrations")

    def migrated(*, through: bool) -> int:
        directory = tmp_path / str(through)
        directory.mkdir()
        for path in sorted(source.glob("*.sql")):
            if path.stem < name or (through and path.stem == name):
                shutil.copy(path, directory / path.name)
        return run_migrate(hub_db.migrate_env(), directory=directory)[1]

    assert migrated(through=False) == 0
    wgs = {kind: UUID(str(uuid7())) for kind in ("never", "lost", "defaults", "current", "older", "disputed")}
    with hub_db.connect(hub_db.owner_role, autocommit=True) as owner:
        org = UUID(str(uuid7()))
        owner.execute(
            "INSERT INTO hub.org (id, private, default_wg, created_by, created_at, log_head_seq, log_head_hash)"
            " VALUES (%s, false, %s, %s, %s, 0, 'h')",
            (org, wgs["never"], UUID(str(uuid7())), AT),
        )
        for wg in wgs.values():
            owner.execute(
                "INSERT INTO hub.wg (id, org_id, is_default, created_seq) VALUES (%s, %s, false, 1)", (wg, org)
            )
        took(owner.execute, wgs["lost"], 1, 1)
        took(owner.execute, wgs["lost"], 2, 2)
        kept_for(owner.execute, wgs["defaults"], 0, 3)
        for kind in ("current", "older", "disputed"):
            took(owner.execute, wgs[kind], 1, 1)
            kept_for(owner.execute, wgs[kind], 1, 2, disputed=6 if kind == "disputed" else None)
        took(owner.execute, wgs["older"], 4, 4)
        took(owner.execute, wgs["older"], 5, 5)
    assert migrated(through=True) == 0
    with hub_db.connect(hub_db.owner_role, autocommit=True) as owner:
        found = {}
        for kind, wg in wgs.items():
            row = owner.execute(STORED, (wg,)).fetchone()
            minutes = [
                None if at is None else at if at == EPOCH else (at - AT).total_seconds() / 60
                for at in ((row[2], row[4]) if row is not None else ())
            ]
            found[kind] = None if row is None else (row[0], row[1], row[3], *minutes)
    assert found == {
        "never": None,
        "lost": ("stale", 2, None, 2, EPOCH),
        "defaults": ("current", 0, None, 3, None),
        "current": ("current", 1, None, 2, None),
        "older": ("stale", 5, None, 5, 4),  # since the first event after the kept one
        "disputed": ("disputed", 1, None, 6, 6),
    }


SELECTED = "SELECT state, newest_seq, newest_id, since, held_since FROM hub.wg_merge_constraints_state WHERE wg_id = %s"


def test_the_selected_settings_event_is_the_latest_signed_one_in_any_order_of_arrival(
    owner: psycopg.Connection[Any],
) -> None:
    """The stored state names the settings event the clients select (`agent_platform.wgsettings.current`, ADR-039):
    the latest by the signed time and then by the ID, whichever the hub received last, and never one signed more than
    120 seconds after the hub received it. Only the constraints of that event make the workgroup current."""
    wg = UUID(str(uuid7()))

    def stored() -> tuple[Any, ...]:
        [row] = owner.execute(SELECTED, (wg,)).fetchall()
        return tuple(row[:3])

    late = took(owner.execute, wg, 1, 5)
    took(owner.execute, wg, 2, 6, signed=3)  # received last, signed first: no reader takes it as the settings
    assert stored() == ("stale", 1, late)
    kept_for(owner.execute, wg, 2, 7)  # the constraints of the event nobody reads
    assert stored() == ("stale", 1, late)
    kept_for(owner.execute, wg, 1, 8)
    assert stored() == ("current", 1, late)
    took(owner.execute, wg, 3, 9, signed=11.5)  # signed 150 seconds after the hub received it: left out
    assert stored() == ("current", 1, late)
    edge = took(owner.execute, wg, 4, 9, signed=11)  # 120 seconds: still in time
    assert stored() == ("stale", 4, edge)
    low, high = sorted((UUID(str(uuid7())), UUID(str(uuid7()))), key=str)
    took(owner.execute, wg, 5, 12, ident=high)
    took(owner.execute, wg, 6, 12, ident=low)  # the same signed time: the greater ID, as for the clients
    assert stored() == ("stale", 5, high)
    took(owner.execute, wg, 7, 13, signed=12.5)
    kept_for(owner.execute, wg, 7, 14)
    assert stored()[:2] == ("current", 7)


def test_the_hub_keeps_the_constraints_of_the_settings_every_member_reads(checkpoints: Checkpoints) -> None:
    """A publication is kept for the settings event the clients select, in whatever order the hub received the events:
    the one signed last, never one signed out of time. The merges of the workgroup are judged by those constraints."""
    scene_ = checkpoints.scene
    pull(checkpoints, 64)
    pinned = request(checkpoints, 64)
    seq, event = settings_event(checkpoints)
    earlier, old = settings_event(checkpoints, ahead_s=-60)  # received last, signed a minute before the first
    ahead, future = settings_event(checkpoints, ahead_s=121)  # signed out of time
    assert seq < earlier < ahead
    listed = error(scene_.reader.browser.get(path(checkpoints)))[1]
    assert (listed["newest_seq"], listed["state"]) == (seq, "stale")
    assert publish(checkpoints, body(earlier, old)) == STALE
    assert publish(checkpoints, body(ahead, future)) == STALE
    assert check(checkpoints, pinned) == constraints.CRITERIA
    status, kept = publish(checkpoints, body(seq, event, merge_criteria=STRICT))
    assert (status, kept["scope_seq"], kept["current"]) == (200, seq, True), kept
    assert state(checkpoints) == "current"
    assert check(checkpoints, pinned) == constraints.UNREAD  # judged by the strict criteria of the selected event
    with checkpoints.outbox.hub.pool.connection() as connection:
        assert constraints.judged(connection, [UUID(str(scene_.wg))]) == {UUID(str(scene_.wg))}
        assert constraints.newest(connection, UUID(str(scene_.wg))).event_id == UUID(event)


def test_the_existing_workgroups_keep_the_selected_event_with_the_migration(
    hub_db: HubDatabase, tmp_path: Path
) -> None:
    """MIG-01 for migration `20270101120000_merge_constraints_selected_event`: on the schema before it, a workgroup
    whose newest settings event is the same by number and by signed time stays exactly as it is, also with a number as
    large as a long-lived scope has; one whose events arrived against their signed order gets the event its clients
    select and is stale for it; one whose only event was signed out of time has none selected."""
    name = "20270101120000_merge_constraints_selected_event"
    source = Path(migrate.__file__).with_name("migrations")

    def migrated(*, through: bool) -> int:
        directory = tmp_path / str(through)
        directory.mkdir()
        for path in sorted(source.glob("*.sql")):
            if path.stem < name or (through and path.stem == name):
                shutil.copy(path, directory / path.name)
        return run_migrate(hub_db.migrate_env(), directory=directory)[1]

    assert migrated(through=False) == 0
    wgs = {kind: UUID(str(uuid7())) for kind in ("never", "defaults", "long", "reversed", "late", "unpublished")}
    events: dict[str, UUID] = {}
    large = 21135305
    with hub_db.connect(hub_db.owner_role, autocommit=True) as owner:
        kept_for(owner.execute, wgs["defaults"], 0, 3)
        took(owner.execute, wgs["long"], large - 1, 1)
        events["long"] = took(owner.execute, wgs["long"], large, 2)
        kept_for(owner.execute, wgs["long"], large, 3)
        events["reversed"] = took(owner.execute, wgs["reversed"], 1, 5)
        took(owner.execute, wgs["reversed"], 2, 6, signed=3)
        kept_for(owner.execute, wgs["reversed"], 2, 7)  # current by the number, of settings no client reads
        owner.execute(
            "UPDATE hub.wg_merge_constraints_state SET held_since = NULL, told_seq = %s WHERE wg_id = ANY(%s)",
            (large - 1, [wgs["long"], wgs["reversed"]]),
        )
        took(owner.execute, wgs["late"], 1, 1, signed=4)
        kept_for(owner.execute, wgs["late"], 1, 2)
        took(owner.execute, wgs["unpublished"], 1, 1)
        events["unpublished"] = took(owner.execute, wgs["unpublished"], 2, 2)
    assert migrated(through=True) == 0
    with hub_db.connect(hub_db.owner_role, autocommit=True) as owner:
        found = {}
        for kind, wg in wgs.items():
            row = owner.execute(SELECTED, (wg,)).fetchone()
            minutes = [
                None if at is None else at if at == EPOCH else (at - AT).total_seconds() / 60
                for at in (row[3:5] if row is not None else ())
            ]
            found[kind] = None if row is None else (*row[:3], *minutes)
        [(told,)] = owner.execute(
            "SELECT told_seq FROM hub.wg_merge_constraints_state WHERE wg_id = %s", (wgs["long"],)
        ).fetchall()
        [(unmatched,)] = owner.execute(
            "SELECT count(*) FROM hub.wg_merge_constraints_state s WHERE s.newest_id IS NOT NULL AND NOT EXISTS (SELECT"
            " 1 FROM hub.event e WHERE e.scope_id = s.wg_id AND e.scope_seq = s.newest_seq AND e.id = s.newest_id"
            " AND e.ts = s.newest_ts)"
        ).fetchall()
    assert found == {
        "never": None,
        "defaults": ("current", 0, None, 3, EPOCH),
        "long": ("current", large, events["long"], 3, None),  # nothing moved: its merges go on
        "reversed": ("stale", 1, events["reversed"], 5, 5),
        "late": ("stale", 0, None, 2, EPOCH),
        "unpublished": ("stale", 2, events["unpublished"], 2, EPOCH),
    }
    assert (told, unmatched) == (large - 1, 0)


def test_a_dispute_told_only_as_stale_is_to_be_told_after_the_migration(hub_db: HubDatabase, tmp_path: Path) -> None:
    """MIG-01 for migration `20270101124100_merge_constraints_dispute_told`: on the schema before it, a dispute keeps
    `told_seq` of the stale notice. Afterwards only the states nobody was told of are to be told, and a new dispute
    clears `told_seq` itself, while constraints of another event than the selected one still move nothing."""
    name = "20270101124100_merge_constraints_dispute_told"
    source = Path(migrate.__file__).with_name("migrations")
    tell = "UPDATE hub.wg_merge_constraints_state SET told_seq = 1 WHERE wg_id = %s"

    def migrated(*, through: bool) -> int:
        directory = tmp_path / str(through)
        directory.mkdir()
        for path in sorted(source.glob("*.sql")):
            if path.stem < name or (through and path.stem == name):
                shutil.copy(path, directory / path.name)
        return run_migrate(hub_db.migrate_env(), directory=directory)[1]

    def told(owner: psycopg.Connection[Any]) -> dict[str, tuple[str, int | None]]:
        rows = {kind: owner.execute(STORED, (wg,)).fetchall() for kind, wg in wgs.items()}
        return {kind: (row[0], row[3]) for kind, [row] in rows.items()}

    assert migrated(through=False) == 0
    causes = {
        "stale": "stale",
        "stale_then_disputed": "stale",
        "disputed": "disputed",
        "selected_again": "disputed",  # told as disputed, and stale since the hub selects by the signed time
        "later": "stale",
    }
    wgs = {kind: UUID(str(uuid7())) for kind in causes}
    with hub_db.connect(hub_db.owner_role, autocommit=True) as owner:
        for kind, wg in wgs.items():
            took(owner.execute, wg, 1, 1)
            owner.execute(tell, (wg,))
            owner.execute(
                "INSERT INTO hub.notification (id, recipient_id, kind, org_id, wg_id, ref, created_at)"
                " VALUES (%s, %s, 'workgroup.merge_constraints', %s, %s, %s, %s)",
                (UUID(str(uuid7())), wg, wg, wg, f"{causes[kind]}:1", AT),
            )
            if kind.endswith("disputed"):
                kept_for(owner.execute, wg, 1, 2, disputed=3)
        assert told(owner)["stale_then_disputed"] == ("disputed", 1)  # on the schema before: still the stale notice
    assert migrated(through=True) == 0
    with hub_db.connect(hub_db.owner_role, autocommit=True) as owner:
        later = wgs["later"]
        kept_for(owner.execute, later, 2, 2, disputed=3)  # of another event than the selected one
        assert told(owner) == {
            "stale": ("stale", 1),
            "stale_then_disputed": ("disputed", None),
            "disputed": ("disputed", 1),
            "selected_again": ("stale", None),
            "later": ("stale", 1),
        }
        kept_for(owner.execute, later, 1, 4)
        kept_for(owner.execute, later, 1, 4, disputed=5)
        assert told(owner)["later"] == ("disputed", None)
        owner.execute(tell, (later,))
        kept_for(owner.execute, later, 1, 4, disputed=6)  # the same dispute again
        assert told(owner)["later"] == ("disputed", 1)
        # a restore writes the disputed constraints before their event, and the admins are told in between
        wgs["restored"] = UUID(str(uuid7()))
        kept_for(owner.execute, wgs["restored"], 1, 2, disputed=3)
        owner.execute(tell, (wgs["restored"],))
        took(owner.execute, wgs["restored"], 1, 1)
        assert told(owner)["restored"] == ("disputed", 1)


PUBLISHED = (
    "INSERT INTO hub.wg_merge_constraints (" + constraints.COLUMNS + ") VALUES (%s, %s, %s, %s, 0, 'review', false, 0,"
    " false, '{}', 'user', %s, %s, NULL) ON CONFLICT (wg_id) DO UPDATE SET org_id = EXCLUDED.org_id,"
    " scope_seq = EXCLUDED.scope_seq, event_id = EXCLUDED.event_id, passed_verdicts = EXCLUDED.passed_verdicts,"
    " verdict_profile = EXCLUDED.verdict_profile, checks_green = EXCLUDED.checks_green,"
    " github_approvals = EXCLUDED.github_approvals, separate_duties = EXCLUDED.separate_duties,"
    " protected_branches = EXCLUDED.protected_branches, published_kind = EXCLUDED.published_kind,"
    " published_by = EXCLUDED.published_by, published_at = EXCLUDED.published_at, disputed_at = EXCLUDED.disputed_at"
)
"""The write of a publication, column for column the one of `constraints.publish`: workgroup, organization, number and
ID of the settings event, person and time."""
BY_NUMBER = (
    "SELECT scope_seq, id FROM hub.event WHERE scope_id = %s AND kind = 'settings.workgroup'"
    " ORDER BY scope_seq DESC LIMIT 1"
)
"""The settings event the hub code of the release before publishes for: the one with the highest number, whatever its
signed time."""
WHOLE = (
    "SELECT state, newest_seq, newest_id, since, held_since, told_seq FROM hub.wg_merge_constraints_state"
    " WHERE wg_id = %s"
)
UNTOLD = (
    "SELECT count(*) FROM hub.wg_merge_constraints_state WHERE wg_id = %s AND state <> 'current'"
    " AND told_seq IS DISTINCT FROM newest_seq"
)
"""Whether the pass of `agent_hub.notifications.constraints` takes the workgroup (the condition of its `_UNTOLD`)."""


def kept_by_number(run: Callable[..., Any], wg: UUID, minute: int) -> int:
    """The hub code of the release before keeps constraints `minute` minutes after `AT`: for the settings event with
    the highest number, by the same write; that number."""
    [(seq, event)] = run(BY_NUMBER, (wg,)).fetchall()
    run(PUBLISHED, (wg, wg, seq, event, wg, AT + timedelta(minutes=minute)))
    return int(seq)


def minute_of(at: datetime | None) -> Any:
    """A stored time as minutes after `AT`; `EPOCH` and None as they are."""
    return at if at is None or at == EPOCH else (at - AT).total_seconds() / 60


def whole(run: Callable[..., Any], wg: UUID) -> tuple[Any, ...]:
    """`(state, newest_seq, newest_id, since, held_since, told_seq)` of a workgroup, the times by `minute_of`."""
    [row] = run(WHOLE, (wg,)).fetchall()
    return (*row[:3], minute_of(row[3]), minute_of(row[4]), row[5])


def test_kept_constraints_of_another_event_make_the_selected_one_stale_at_once(owner: psycopg.Connection[Any]) -> None:
    """Whoever writes the one kept row, the stored state says what it is worth for the selected settings event: a row
    of another event - here written as the hub code of the release before writes it, for the highest number - makes the
    workgroup stale in the same transaction. The selected event stays, its admins are to be told, and the constraints
    of the selected event published again make it current and take the merges refused in between up again."""
    wg, run = UUID(str(uuid7())), owner.execute
    selected = took(run, wg, 1, 5)
    took(run, wg, 2, 6, signed=3)  # the higher number, signed first: no reader takes it as the settings
    kept_for(run, wg, 1, 7)
    run("UPDATE hub.wg_merge_constraints_state SET held_since = NULL, told_seq = 1 WHERE wg_id = %s", (wg,))
    assert whole(run, wg) == ("current", 1, selected, 7, None, 1)
    assert kept_by_number(run, wg, 8) == 2
    assert whole(run, wg) == ("stale", 1, selected, 8, 8, None)
    assert run(UNTOLD, (wg,)).fetchall() == [(1,)]
    run("UPDATE hub.wg_merge_constraints_state SET told_seq = 1 WHERE wg_id = %s", (wg,))
    assert kept_by_number(run, wg, 9) == 2  # said again: no time moves and nobody is told twice
    assert whole(run, wg) == ("stale", 1, selected, 8, 8, 1)
    kept_for(run, wg, 1, 10)  # published again for the selected event
    assert whole(run, wg) == ("current", 1, selected, 10, 8, None)
    kept_for(run, wg, 1, 10, disputed=11)
    assert whole(run, wg) == ("disputed", 1, selected, 11, 8, None)
    assert kept_by_number(run, wg, 12) == 2  # a disputed row replaced alike
    assert whole(run, wg) == ("stale", 1, selected, 12, 8, None)
    later = took(run, wg, 3, 13)  # the next settings event is selected as ever
    assert whole(run, wg)[:3] == ("stale", 3, later)
    assert kept_by_number(run, wg, 14) == 3
    assert whole(run, wg) == ("current", 3, later, 14, 8, None)


@pytest.mark.parametrize("first", ["event", "kept"])
@pytest.mark.parametrize("disputed", [False, True])
def test_without_a_selected_event_only_the_constraints_of_no_event_are_current(
    owner: psycopg.Connection[Any], first: str, *, disputed: bool
) -> None:
    """A workgroup whose settings events were all signed out of time has none selected, as for its clients: kept
    constraints of an event with a number are stale there on every write - a restore in either order, and the write of
    the hub code of the release before - and the stored number is the one of no event. Only the defaults are current,
    until an event signed in time is selected and its constraints are kept."""
    wg, run = UUID(str(uuid7())), owner.execute
    changes: list[Callable[[], Any]] = [
        lambda: took(run, wg, 1, 1, signed=4),  # signed 180 seconds after the hub received it
        lambda: kept_for(run, wg, 1, 2, disputed=3 if disputed else None),
    ]
    for change in changes if first == "event" else reversed(changes):
        change()
    assert whole(run, wg)[:3] == ("stale", 0, None)
    assert kept_by_number(run, wg, 5) == 1
    assert whole(run, wg)[:3] == ("stale", 0, None)
    assert run(UNTOLD, (wg,)).fetchall() == [(1,)]
    kept_for(run, wg, 0, 6)  # the defaults, as the clients of such a workgroup read them
    assert whole(run, wg)[:4] == ("current", 0, None, 6)
    kept_for(run, wg, 1, 7)
    assert whole(run, wg)[:4] == ("stale", 0, None, 7)
    event = took(run, wg, 2, 8)
    assert whole(run, wg)[:3] == ("stale", 2, event)
    kept_for(run, wg, 2, 9)
    assert whole(run, wg)[:4] == ("current", 2, event, 9)


def test_the_existing_workgroups_follow_the_selected_event_after_the_migration(
    hub_db: HubDatabase, tmp_path: Path
) -> None:
    """MIG-01 for migration `20270101170500_merge_constraints_kept_follow_selected`: on the schema before it, a kept
    row of another event than the selected one leaves the stored state as it was, and one of a numbered event is
    current without a selected event. Afterwards each such workgroup is stale since that row was written and to be
    told, with the selected event it had or the number of none; every other row is untouched, and the trigger holds
    the same for what is written from then on."""
    name = "20270101170500_merge_constraints_kept_follow_selected"
    source = Path(migrate.__file__).with_name("migrations")

    def migrated(*, through: bool) -> int:
        directory = tmp_path / str(through)
        directory.mkdir()
        for path in sorted(source.glob("*.sql")):
            if path.stem < name or (through and path.stem == name):
                shutil.copy(path, directory / path.name)
        return run_migrate(hub_db.migrate_env(), directory=directory)[1]

    assert migrated(through=False) == 0
    kinds = ("replaced", "numbered", "numbered_disputed", "current", "defaults", "stale", "older")
    wgs = {kind: UUID(str(uuid7())) for kind in kinds}
    events: dict[str, UUID] = {}
    with hub_db.connect(hub_db.owner_role, autocommit=True) as owner:
        run = owner.execute
        events["replaced"] = took(run, wgs["replaced"], 1, 5)
        took(run, wgs["replaced"], 2, 6, signed=3)
        kept_for(run, wgs["replaced"], 1, 7)
        told = "UPDATE hub.wg_merge_constraints_state SET told_seq = 1 WHERE wg_id = %s"
        run(told.replace("SET", "SET held_since = NULL,"), (wgs["replaced"],))
        assert kept_by_number(run, wgs["replaced"], 8) == 2
        for kind in ("numbered", "numbered_disputed"):
            took(run, wgs[kind], 1, 1, signed=4)
            kept_for(run, wgs[kind], 1, 2, disputed=3 if kind.endswith("disputed") else None)
        events["current"] = took(run, wgs["current"], 1, 1)
        kept_for(run, wgs["current"], 1, 2)
        kept_for(run, wgs["defaults"], 0, 3)
        events["stale"] = took(run, wgs["stale"], 1, 1)
        run(told, (wgs["stale"],))
        took(run, wgs["older"], 1, 1)
        kept_for(run, wgs["older"], 1, 2)
        events["older"] = took(run, wgs["older"], 2, 3)
        before = {kind: whole(run, wg) for kind, wg in wgs.items()}
    assert {kind: before[kind][:3] for kind in ("replaced", "numbered", "numbered_disputed")} == {
        "replaced": ("current", 1, events["replaced"]),  # though the kept row is the one of event 2
        "numbered": ("current", 1, None),
        "numbered_disputed": ("disputed", 1, None),
    }
    assert migrated(through=True) == 0
    with hub_db.connect(hub_db.owner_role, autocommit=True) as owner:
        run = owner.execute
        after = {kind: whole(run, wg) for kind, wg in wgs.items()}
        assert after == {
            "replaced": ("stale", 1, events["replaced"], 8, 8, None),
            "numbered": ("stale", 0, None, 2, EPOCH, None),
            "numbered_disputed": ("stale", 0, None, 3, EPOCH, None),
            "current": before["current"],
            "defaults": before["defaults"],
            "stale": before["stale"],
            "older": before["older"],
        }
        assert (after["current"][0], after["defaults"][0], after["stale"][5]) == ("current", "current", 1)
        untold = {kind for kind, wg in wgs.items() if run(UNTOLD, (wg,)).fetchall() == [(1,)]}
        assert untold == {"replaced", "numbered", "numbered_disputed", "older"}
        kept_for(run, wgs["replaced"], 1, 9)  # published again for the selected event
        assert whole(run, wgs["replaced"]) == ("current", 1, events["replaced"], 9, 8, None)
        assert kept_by_number(run, wgs["numbered"], 10) == 1
        assert whole(run, wgs["numbered"]) == after["numbered"]


WAITING = (
    "SELECT count(*) FROM pg_catalog.pg_locks l JOIN pg_catalog.pg_class c ON c.oid = l.relation"
    " WHERE c.relname = 'wg_merge_constraints' AND NOT l.granted"
    " AND l.database = (SELECT d.oid FROM pg_catalog.pg_database d WHERE d.datname = current_database())"
)
"""The transactions of this database that wait for a lock on the kept rows."""


@pytest.mark.parametrize("rule", ["pending as well", "applied before"])
def test_the_repair_of_the_existing_workgroups_waits_for_running_writers(
    hub_db: HubDatabase, tmp_path: Path, rule: str
) -> None:
    """MIG-01 for migration `20270101170400_merge_constraints_repair_waits`: the run waits for a transaction that
    writes a kept row and is still open when it starts, whether migration
    `20270101170500_merge_constraints_kept_follow_selected` is pending with it or applied already. After it every
    existing row says what its kept row is worth, also the one of that writer, and a row that is right is untouched."""
    name = "20270101170400_merge_constraints_repair_waits"
    follows = "20270101170500_merge_constraints_kept_follow_selected"
    source = Path(migrate.__file__).with_name("migrations")

    def directory(label: str, wanted: Callable[[str], bool]) -> Path:
        made = tmp_path / label
        made.mkdir()
        for path in sorted(source.glob("*.sql")):
            if wanted(path.stem):
                shutil.copy(path, made / path.name)
        return made

    before = directory("before", lambda stem: stem < name or (rule == "applied before" and stem == follows))
    assert run_migrate(hub_db.migrate_env(), directory=before)[1] == 0
    wgs = {kind: UUID(str(uuid7())) for kind in ("written", "left", "right")}
    events: dict[str, UUID] = {}
    with hub_db.connect(hub_db.owner_role, autocommit=True) as owner:
        run = owner.execute
        for kind, wg in wgs.items():
            events[kind] = took(run, wg, 1, 5)
            took(run, wg, 2, 6, signed=3)  # the higher number, signed first: not the selected one
            kept_for(run, wg, 1, 7)
        assert kept_by_number(run, wgs["left"], 8) == 2
        # a stored state that does not fit its kept row, whichever function stored it
        run("UPDATE hub.wg_merge_constraints_state SET state = 'current' WHERE wg_id = %s", (wgs["left"],))
        right = whole(run, wgs["right"])
        results: list[int] = []
        both = directory("both", lambda stem: stem <= follows)
        worker = threading.Thread(target=lambda: results.append(run_migrate(hub_db.migrate_env(), directory=both)[1]))
        with hub_db.connect(hub_db.writer_role) as writer:
            assert kept_by_number(writer.execute, wgs["written"], 9) == 2  # written, and its transaction still open
            worker.start()
            deadline = time.monotonic() + 30
            while worker.is_alive() and run(WAITING).fetchall() == [(0,)] and time.monotonic() < deadline:
                time.sleep(0.05)
            assert worker.is_alive()
            assert run(WAITING).fetchall() == [(1,)]
            writer.commit()
        worker.join(60)
        assert results == [0]
        assert whole(run, wgs["written"])[:4] == ("stale", 1, events["written"], 9)
        assert whole(run, wgs["left"])[:4] == ("stale", 1, events["left"], 8)
        assert whole(run, wgs["right"]) == right
        assert right[:3] == ("current", 1, events["right"])


LOCK_WAITS = (
    "SELECT c.relname::text, count(*) FROM pg_catalog.pg_locks l JOIN pg_catalog.pg_class c ON c.oid = l.relation"
    " WHERE c.relname IN ('wg_merge_constraints', 'wg_merge_constraints_state') AND NOT l.granted"
    " AND l.database = (SELECT d.oid FROM pg_catalog.pg_database d WHERE d.datname = current_database())"
    " GROUP BY c.relname"
)
"""The transactions of this database that wait for a lock on the kept rows or on the stored state, per table."""


def test_a_run_of_the_migrations_takes_the_kept_rows_before_the_stored_state(
    hub_db: HubDatabase, tmp_path: Path
) -> None:
    """MIG-01 for migration `20270101115900_merge_constraints_kept_rows_first`: with every migration pending that
    takes the stored state of the merge constraints or the kept rows, the run waits for an open transaction that wrote
    a kept row at the lock on the kept rows, before it asks for the stored state - the order of a publication. It ends
    once that transaction does. Red without the migration: the run asks for the table of the stored state first."""
    name = "20270101115900_merge_constraints_kept_rows_first"
    follows = "20270101170500_merge_constraints_kept_follow_selected"
    source = Path(migrate.__file__).with_name("migrations")

    def directory(label: str, wanted: Callable[[str], bool]) -> Path:
        made = tmp_path / label
        made.mkdir()
        for path in sorted(source.glob("*.sql")):
            if wanted(path.stem):
                shutil.copy(path, made / path.name)
        return made

    assert run_migrate(hub_db.migrate_env(), directory=directory("before", lambda stem: stem < name))[1] == 0
    wg = UUID(str(uuid7()))
    results: list[int] = []
    pending = directory("pending", lambda stem: stem <= follows)
    worker = threading.Thread(target=lambda: results.append(run_migrate(hub_db.migrate_env(), directory=pending)[1]))
    with hub_db.connect(hub_db.owner_role, autocommit=True) as owner, hub_db.connect(hub_db.writer_role) as writer:
        kept_for(writer.execute, wg, 0, 7)  # written with its stored state, and the transaction still open
        worker.start()
        deadline = time.monotonic() + 30
        while worker.is_alive() and owner.execute(LOCK_WAITS).fetchall() == [] and time.monotonic() < deadline:
            time.sleep(0.05)
        assert worker.is_alive()
        assert owner.execute(LOCK_WAITS).fetchall() == [("wg_merge_constraints", 1)]
        writer.commit()
        worker.join(60)
        assert results == [0]
        assert owner.execute(SELECTED, (wg,)).fetchall()[0][:3] == ("current", 0, None)


STATE_LOCKS = (
    "SELECT count(*) FROM pg_catalog.pg_locks l JOIN pg_catalog.pg_class c ON c.oid = l.relation"
    " WHERE c.relname = 'wg_merge_constraints_state' AND l.pid NOT IN (pg_backend_pid(), %s)"
    " AND l.database = (SELECT d.oid FROM pg_catalog.pg_database d WHERE d.datname = current_database())"
)
"""The locks on the table of the stored state, held or asked for, of every other transaction than the asking one and
the one named."""


def test_a_publication_beside_a_run_of_the_migrations_takes_the_kept_rows_first(
    checkpoints: Checkpoints, migrated_db: HubDatabase
) -> None:
    """A transaction takes the two tables as a run of the migrations does that stands before
    `20270101124100_merge_constraints_dispute_told`: the kept rows against writes
    (`20270101115900_merge_constraints_kept_rows_first`), then the table of the stored state as a change of its columns
    takes it. A publication that begins in between waits at the kept rows and has nothing of the stored state, so the
    run gets that table at once, and the publication is kept when the run ends. Red without `constraints.KEPT_FIRST`:
    the waiting publication has read the stored state and holds its table."""
    seq, event = settings_event(checkpoints)
    answers: list[tuple[int, Any]] = []
    worker = threading.Thread(target=lambda: answers.append(publish(checkpoints, body(seq, event))))
    owner_role = migrated_db.owner_role
    with migrated_db.connect(owner_role, autocommit=True) as watch, migrated_db.connect(owner_role) as run:
        try:
            run.execute("SET LOCAL lock_timeout = '5s'")  # a regression fails an assertion below, it never hangs
            run.execute("LOCK TABLE hub.wg_merge_constraints IN SHARE ROW EXCLUSIVE MODE")
            worker.start()
            deadline = time.monotonic() + 30
            while worker.is_alive() and watch.execute(LOCK_WAITS).fetchall() == [] and time.monotonic() < deadline:
                time.sleep(0.05)
            assert worker.is_alive()
            assert watch.execute(LOCK_WAITS).fetchall() == [("wg_merge_constraints", 1)]
            assert watch.execute(STATE_LOCKS, (run.info.backend_pid,)).fetchall() == [(0,)]
            run.execute("LOCK TABLE hub.wg_merge_constraints_state IN ACCESS EXCLUSIVE MODE")
            assert answers == []
            run.commit()
        finally:
            run.rollback()
            if worker.ident is not None:
                worker.join(60)
    [(status, kept)] = answers
    assert (status, kept["scope_seq"], kept["current"]) == (200, seq, True), kept
    assert state(checkpoints) == "current"


# ---------------------------------------------------------------------------------------------- the check


def request(
    checkpoints: Checkpoints,
    number: int,
    base: str = "develop",
    head: str = HEAD,
    *,
    org: str | None = None,
    wg: str | None = None,
) -> Pinned:
    """A queued merge request of the hub's own path for pull request `number` of `dfxswiss/agent` of `org` and `wg`
    (the scene's by default)."""
    desk, ident = checkpoints.outbox.desk, uuid7()
    desk.execute(
        "INSERT INTO hub.merge_request (id, org_id, wg_id, repo, number, base, head_sha, actor_kind, origin,"
        " policy_version, idempotency_key, state, created_at, updated_at) VALUES (%s, %s, %s, 'dfxswiss/agent', %s, %s,"
        " %s, 'hub', 'auto_merge', 'v1', %s, 'queued', now(), now())",
        ident,
        org or desk.org,
        wg or desk.wg,
        number,
        base,
        head,
        f"key-{ident}",
    )
    return Pinned(str(ident), "dfxswiss/agent", number, base, head, "v1", 0, origin="auto_merge", person=False)


def keep(checkpoints: Checkpoints, **values: Any) -> None:
    """Constraints of the newest settings event kept for the scene's workgroup (a new event first)."""
    seq, event = settings_event(checkpoints)
    status, kept = publish(checkpoints, body(seq, event, **values))
    assert status == 200, kept


def facts(
    checkpoints: Checkpoints, number: int, *, head: str = HEAD, read: bool = True, age_s: int = 0, **kept: Any
) -> None:
    """The hub's kept facts of pull request `number` built for `head` `age_s` seconds ago."""
    desk, now = checkpoints.outbox.desk, checkpoints.outbox.hub.clock()
    built = now - timedelta(seconds=age_s)
    desk.execute(
        "INSERT INTO hub.core_pull_facts (repo_id, number, org_id, head_sha, base_ref, facts, checks_read, built_at,"
        " source_read_at) VALUES (%s, %s, %s, %s, 'develop', %s, %s, %s, GREATEST(%s, now()))"
        " ON CONFLICT (repo_id, number) DO UPDATE"
        " SET head_sha = EXCLUDED.head_sha, facts = EXCLUDED.facts, checks_read = EXCLUDED.checks_read,"
        " built_at = EXCLUDED.built_at, source_read_at = EXCLUDED.source_read_at",
        repo_id(checkpoints),
        number,
        desk.org,
        head,
        Jsonb({"open": True, "heavy_rows_v2": "success", "rules_files": "none", **kept}),
        read,
        built,
        built + timedelta(days=1),
    )


def check(checkpoints: Checkpoints, pinned: Pinned) -> str | None:
    hub = checkpoints.outbox.hub
    with hub.pool.connection() as connection:
        return constraints.KeptCriteria(hub.clock)(connection, pinned)


def run(checkpoints: Checkpoints, kind: str, name: str, status: str, conclusion: str | None) -> None:
    """A check run or status of the head as the reader keeps it."""
    checkpoints.outbox.desk.execute(
        "INSERT INTO hub.core_check (id, org_id, repo_id, head_sha, kind, name, status, conclusion, github_id, read_at)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, 1, now())",
        uuid7(),
        checkpoints.outbox.desk.org,
        repo_id(checkpoints),
        HEAD,
        kind,
        name,
        status,
        conclusion,
    )


def test_no_current_constraints_refuse_every_merge(checkpoints: Checkpoints) -> None:
    pull(checkpoints, 40)
    pinned = request(checkpoints, 40)
    assert check(checkpoints, pinned) == constraints.CRITERIA  # none kept
    keep(checkpoints)
    assert check(checkpoints, pinned) is None  # the defaults ask for nothing
    settings_event(checkpoints)
    assert check(checkpoints, pinned) == constraints.CRITERIA  # a newer settings event: the kept ones are stale
    unknown = Pinned(str(uuid7()), "dfxswiss/agent", 40, "develop", HEAD, "v1", 0)
    assert check(checkpoints, unknown) == constraints.CRITERIA


def keeps_by_number(checkpoints: Checkpoints) -> int:
    """The hub code of the release before keeps the default constraints of the scene's workgroup, for the settings
    event with the highest number (`kept_by_number`, by the scene's writer at the hub's time); that number."""
    desk = checkpoints.outbox.desk
    [(seq, event)] = desk.rows(BY_NUMBER, desk.wg)
    desk.execute(PUBLISHED, desk.wg, desk.org, seq, event, checkpoints.scene.writer.id, checkpoints.outbox.hub.clock())
    return int(seq)


def test_a_workgroup_is_never_shown_current_while_its_merges_are_refused(checkpoints: Checkpoints) -> None:
    """Constraints kept for another settings event than the selected one refuse the merges, and the page, the cause
    and the alarm say so from the same transaction on: the workgroup reads `stale` for the event it had selected, and
    that event's constraints published again make it current and its merges pass."""
    scene_, desk = checkpoints.scene, checkpoints.outbox.desk
    pull(checkpoints, 66)
    pinned = request(checkpoints, 66)
    seq, event = settings_event(checkpoints)
    other, _old = settings_event(checkpoints, ahead_s=-60)  # the higher number, signed a minute before the first
    assert seq < other
    assert publish(checkpoints, body(seq, event))[0] == 200
    assert (state(checkpoints), check(checkpoints, pinned)) == ("current", None)
    assert keeps_by_number(checkpoints) == other
    listed = error(scene_.reader.browser.get(path(checkpoints)))[1]
    assert (listed["state"], listed["newest_seq"], listed["constraints"]["current"]) == ("stale", seq, False)
    assert check(checkpoints, pinned) == constraints.CRITERIA
    wg = UUID(str(scene_.wg))
    with checkpoints.outbox.hub.pool.connection() as connection:
        assert constraints.judged(connection, [wg]) == set()
        assert constraints.causes(connection, [wg])[wg].state == "stale"
    assert desk.rows(UNTOLD, desk.wg) == [(1,)]
    status, kept = publish(checkpoints, body(seq, event))
    assert (status, kept["scope_seq"], kept["current"]) == (200, seq, True), kept
    assert (state(checkpoints), check(checkpoints, pinned)) == ("current", None)


def test_the_check_takes_numbered_constraints_only_for_the_selected_event(checkpoints: Checkpoints) -> None:
    """A workgroup without a selected settings event merges on the defaults alone: kept constraints of an event with
    a number are stale and refuse every merge, and the check reads that from the selected event itself, whatever state
    and number the stored row holds. The defaults, published, are current."""
    scene_, desk = checkpoints.scene, checkpoints.outbox.desk
    pull(checkpoints, 67)
    pinned = request(checkpoints, 67)
    seq, _event = settings_event(checkpoints, ahead_s=121)  # signed out of time: no reader takes it
    assert keeps_by_number(checkpoints) == seq
    listed = error(scene_.reader.browser.get(path(checkpoints)))[1]
    assert (listed["state"], listed["newest_seq"], listed["constraints"]["current"]) == ("stale", 0, False)
    wg = UUID(str(scene_.wg))

    def judged() -> set[UUID]:
        with checkpoints.outbox.hub.pool.connection() as connection:
            return constraints.judged(connection, [wg])

    assert (check(checkpoints, pinned), judged()) == (constraints.CRITERIA, set())
    # a stored row that names the number of the kept constraints without a selected event
    desk.execute(
        "UPDATE hub.wg_merge_constraints_state SET state = 'current', newest_seq = %s WHERE wg_id = %s", seq, desk.wg
    )
    assert (check(checkpoints, pinned), judged()) == (constraints.CRITERIA, set())
    status, kept = publish(checkpoints, body())
    assert (status, kept["scope_seq"], kept["current"]) == (200, 0, True), kept
    assert (state(checkpoints), check(checkpoints, pinned), judged()) == ("current", None, {wg})


def test_a_protected_base_passed_verdicts_and_separate_duties_are_never_met(checkpoints: Checkpoints) -> None:
    """Passed verdicts and separate duties are never counted as met: the hub reads no verdict, and it merges as the
    same App that authors and pushes the agents' commits without keeping who made or pushed a head's commits (the
    owner's decision of 2026-12-19), so such a workgroup's finished links wait `constraints_unjudged` and a person
    merges them (no device merges since WP-29a)."""
    pull(checkpoints, 41, base="Release/2026")
    keep(checkpoints, protected_branches=["release/*"])
    assert check(checkpoints, request(checkpoints, 41, base="Release/2026")) == constraints.PROTECTED  # without case
    assert check(checkpoints, request(checkpoints, 42, base="refs/heads/release/x")) == constraints.PROTECTED
    assert check(checkpoints, request(checkpoints, 43, base="develop")) is None
    keep(checkpoints, separate_duties=True)
    assert check(checkpoints, request(checkpoints, 50, base="develop")) == constraints.DUTIES
    keep(checkpoints, merge_criteria={"passed_verdicts": 1}, separate_duties=True)
    assert check(checkpoints, request(checkpoints, 44)) == constraints.VERDICTS
    hub = checkpoints.outbox.hub
    with hub.pool.connection() as connection:
        assert constraints.judged(connection, [UUID(str(checkpoints.scene.wg))]) == set()
    keep(checkpoints)
    with hub.pool.connection() as connection:
        assert constraints.judged(connection, [UUID(str(checkpoints.scene.wg)), UUID(str(uuid7()))]) == {
            UUID(str(checkpoints.scene.wg))
        }
        assert constraints.judged(connection, []) == set()


@pytest.mark.parametrize(
    ("runs", "expected"),
    [
        ([], constraints.NOT_GREEN),  # a head without any check
        ([("status", checks.HUB_STATUS, "completed", "success")], constraints.NOT_GREEN),  # not a check
        ([("status", checks.LIGHT_STATUS, "completed", "success")], constraints.NOT_GREEN),  # nor this one
        ([("check_run", "lint", "completed", "success"), ("status", checks.LIGHT_STATUS, "pending", None)], None),
        ([("check_run", "lint", "in_progress", None)], constraints.NOT_GREEN),
        ([("check_run", "lint", "completed", "failure")], constraints.NOT_GREEN),
        ([("status", "agent/ci", "pending", None)], constraints.NOT_GREEN),
        ([("status", "agent/ci", "completed", "error")], constraints.NOT_GREEN),
        ([("check_run", "lint", "completed", "success"), ("status", "agent/ci", "completed", "success")], None),
        ([("check_run", "lint", "completed", "skipped")], None),
    ],
)
def test_green_checks_of_exactly_the_head(
    checkpoints: Checkpoints, runs: list[tuple[str, str, str, str | None]], expected: str | None
) -> None:
    pull(checkpoints, 45)
    keep(checkpoints, merge_criteria={"checks_green": True})
    pinned = request(checkpoints, 45)
    for found in runs:
        run(checkpoints, *found)
    facts(checkpoints, 45)  # built after the reader kept the head's checks
    assert check(checkpoints, pinned) == expected
    run(checkpoints, "check_run", "late", "completed", "success")
    assert check(checkpoints, pinned) == constraints.UNREAD  # a check the build has not seen: the facts are stale


LINT = ("check_run", "lint", "completed", "success")
LEFT = ("status", "agent/coverage", "completed", "error")
HEAVY = {leftovers.KEY: ["agent/coverage"]}


@pytest.mark.parametrize(
    ("runs", "kept", "expected"),
    [
        ([LINT, LEFT], HEAVY, None),
        ([LINT, ("status", "agent/coverage", "pending", None)], HEAVY, None),
        ([LEFT], HEAVY, constraints.NOT_GREEN),  # no check beside it: a head without any
        ([LINT, LEFT], {}, constraints.NOT_GREEN),  # nobody knows that it is heavy
        ([LINT, LEFT, ("status", "agent/format", "completed", "failure")], HEAVY, constraints.NOT_GREEN),
        ([LINT, LEFT, ("status", checks.HEAVY_ROWS, "completed", "failure")], HEAVY, constraints.NOT_GREEN),
        ([LINT, ("check_run", "agent/coverage", "completed", "failure")], HEAVY, constraints.NOT_GREEN),
    ],
)
def test_what_a_heavy_check_left_is_no_check_of_the_head(
    checkpoints: Checkpoints,
    runs: list[tuple[str, str, str, str | None]],
    kept: dict[str, Any],
    expected: str | None,
) -> None:
    """ADR-4552: the status of a heavy check, which never runs, keeps no head from green; every other one does."""
    pull(checkpoints, 51)
    keep(checkpoints, merge_criteria={"checks_green": True})
    pinned = request(checkpoints, 51)
    for found in runs:
        run(checkpoints, *found)
    facts(checkpoints, 51, **kept)
    assert check(checkpoints, pinned) == expected


def test_checks_and_approvals_need_fresh_facts_of_exactly_the_head(checkpoints: Checkpoints) -> None:
    pull(checkpoints, 46)
    keep(checkpoints, merge_criteria={"checks_green": True})
    pinned = request(checkpoints, 46)
    run(checkpoints, "check_run", "lint", "completed", "success")
    assert check(checkpoints, pinned) == constraints.UNREAD  # no facts at all
    facts(checkpoints, 46, read=False)
    assert check(checkpoints, pinned) == constraints.UNREAD  # the checks did not read in the build
    facts(checkpoints, 46, head="c" * 40)
    assert check(checkpoints, pinned) == constraints.UNREAD  # built for another head
    facts(checkpoints, 46, age_s=3600)
    assert check(checkpoints, pinned) == constraints.UNREAD  # too old
    facts(checkpoints, 46)
    assert check(checkpoints, pinned) is None
    moved = request(checkpoints, 47, head="d" * 40)
    pull(checkpoints, 47)
    facts(checkpoints, 47)
    assert check(checkpoints, moved) == constraints.UNREAD  # the pull request's head is not the pinned one


@pytest.mark.parametrize(("counted", "expected"), [(None, "missing"), ("2", "missing"), (1, "missing"), (2, None)])
def test_approvals_of_exactly_the_head(checkpoints: Checkpoints, counted: Any, expected: str | None) -> None:
    pull(checkpoints, 48)
    keep(checkpoints, merge_criteria={"github_approvals": 2})
    pinned = request(checkpoints, 48)
    facts(checkpoints, 48, **({} if counted is None else {"approvals": counted}))
    assert check(checkpoints, pinned) == (None if expected is None else constraints.APPROVALS)


def test_the_assessor_applies_the_kept_constraints_before_its_own_rules(checkpoints: Checkpoints) -> None:
    """The seam of #1682: with the switch on, the assessor the hub's start installs refuses with the kept constraints'
    reason before the merge assessment, on the request's own connection."""
    hub, desk = checkpoints.outbox.hub, checkpoints.outbox.desk
    pull(checkpoints, 49, base="main")
    desk.execute("UPDATE hub.core_repo SET coordinated = true WHERE id = %s", repo_id(checkpoints))
    pinned = request(checkpoints, 49, base="main")
    assessor = engine.HubAssessor(
        hub.pool, hub.clock, criteria_on_hub=True, criteria=constraints.KeptCriteria(hub.clock)
    )
    assert assessor.assess(pinned).reasons == (constraints.CRITERIA,)  # nothing kept
    keep(checkpoints, protected_branches=["main"])
    found = assessor.assess(pinned)
    assert (found.passes, found.reasons) == (False, (constraints.PROTECTED,))
    keep(checkpoints)
    assert assessor.assess(pinned).reasons not in ((constraints.CRITERIA,), (constraints.PROTECTED,))  # the assessment


def test_two_organizations_never_share_constraints_or_facts(checkpoints: Checkpoints) -> None:
    """The same code for two organizations with different scopes: each holds the repository name in its own kept
    repository (`hub.core_repo` of the organization) and keeps its own workgroup's constraints. One organization's
    constraints, facts and checks never stand for a request of the other, and no repository list decides it."""
    hub, desk = checkpoints.outbox.hub, checkpoints.outbox.desk
    other_org, other_wg = str(uuid7()), str(uuid7())
    # organization A (the scene's): green checks asked for and shown for its head
    pull(checkpoints, 70)
    keep(checkpoints, merge_criteria={"checks_green": True})
    run(checkpoints, "check_run", "lint", "completed", "success")
    facts(checkpoints, 70)
    own = request(checkpoints, 70)
    assert check(checkpoints, own) is None
    # organization B: the same repository name and number in its own scope, nothing kept for its workgroup
    pull(checkpoints, 70, org=other_org)
    foreign = request(checkpoints, 70, org=other_org, wg=other_wg)
    assert check(checkpoints, foreign) == constraints.CRITERIA  # A's constraints never stand for B
    # B keeps its own constraints; A's facts and green checks of the same name and head never count for B
    desk.execute(
        "INSERT INTO hub.wg_merge_constraints (wg_id, org_id, scope_seq, event_id, passed_verdicts, verdict_profile,"
        " checks_green, github_approvals, separate_duties, protected_branches, published_kind, published_by,"
        " published_at) VALUES (%s, %s, 0, NULL, 0, 'review', true, 0, false, '{}', 'user', %s, now())",
        other_wg,
        other_org,
        checkpoints.scene.writer.id,
    )
    assert check(checkpoints, foreign) == constraints.UNREAD  # B has no kept facts of its own
    desk.execute(
        "INSERT INTO hub.core_pull_facts (repo_id, number, org_id, head_sha, base_ref, facts, checks_read, built_at,"
        " source_read_at) VALUES (%s, 70, %s, %s, 'develop', %s, true, %s, now() + interval '1 day')",
        repo_id(checkpoints, other_org),
        other_org,
        HEAD,
        Jsonb({"open": True, "heavy_rows_v2": "success", "rules_files": "none"}),
        hub.clock(),
    )
    assert check(checkpoints, foreign) == constraints.NOT_GREEN  # B's own head has no check run; A's lint is A's
    assert check(checkpoints, own) is None  # B's constraints change nothing for A
    # a request that names B's organization with A's workgroup finds no kept constraints: never A's
    mixed = request(checkpoints, 71, org=other_org)
    assert check(checkpoints, mixed) == constraints.CRITERIA
    with hub.pool.connection() as connection:
        found = constraints.judged(connection, [UUID(str(desk.wg)), UUID(other_wg)])
    assert found == {UUID(str(desk.wg)), UUID(other_wg)}  # each workgroup judged on its own row


def test_the_pattern_matches_as_the_device_does() -> None:
    assert constraints.protected("main", ["main"])
    assert constraints.protected("refs/heads/main", ["main"])
    assert constraints.protected("MAIN", ["main"])
    assert constraints.protected("release/1", ["release/*"])
    assert not constraints.protected("release/1/2", ["release/*"])
    assert not constraints.protected("mainline", ["main"])
    assert not constraints.protected("main", [])
    assert constraints.protected("a.b+c", ["a.b+c"])
    assert not constraints.protected("aXb+c", ["a.b+c"])
    assert constraints.REASONS == (
        "merge_criteria",
        "branch_protected",
        "merge_verdicts_unread",
        "separate_duties_unread",
        "facts_unread",
        "checks_not_green",
        "approvals_missing",
    )
    assert UUID(str(uuid7()))  # the event IDs of the tests are UUIDv7 as the contract asks
