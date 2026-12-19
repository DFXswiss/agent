"""U-HUB-merging (ADR-1316 D-7, ADR-1660 amendment of 2026-12-19): the hub keeps every workgroup's merge constraints
and applies them to its own merges, never weaker ones.

A person with `wg:write` (never a session) or a device assigned to the workgroup publishes the constraints of exactly
the newest `settings.workgroup` event of the workgroup scope the hub holds (`409 conflict` `settings_stale` otherwise,
`constraints_mismatch` for other constraints of the same event); the publication is audited and its history kept. The
check behind the assessment's seam (`constraints.KeptCriteria`) refuses a request whose workgroup has no current kept
constraints, a protected base, passed verdicts it cannot count, and checks or approvals of exactly the pinned head that
the hub's own fresh facts do not show.

Red on the old state: the hub kept no constraint at all and refused every merge with `merge_criteria`."""

from __future__ import annotations

from datetime import timedelta
from typing import Any
from uuid import UUID

import pytest
from psycopg.types.json import Jsonb

from agent_hub.crypto.ids import uuid7
from agent_hub.mergepolicy import constraints, engine
from agent_hub.merging.policy import Pinned
from tests.platform.hub.contexts.support import NOT_CONTRACT, Checkpoints, error
from tests.platform.hub.merging.support import HEAD, pull, repo_id, session_client
from tests.platform.hub.tasks.support import audit_rows

STALE = (409, {"error": "conflict", "detail": {"reason": "settings_stale"}})
MISMATCH = (409, {"error": "conflict", "detail": {"reason": "constraints_mismatch"}})
DEFAULTS = {"passed_verdicts": 0, "verdict_profile": "review", "checks_green": False, "github_approvals": 0}


def path(checkpoints: Checkpoints) -> str:
    return f"/v1/workgroups/{checkpoints.scene.wg}/merge-constraints"


def device_path(checkpoints: Checkpoints) -> str:
    return f"/v1/device/workgroups/{checkpoints.scene.wg}/merge-constraints"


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


def settings_event(checkpoints: Checkpoints, wg: str | None = None) -> tuple[int, str]:
    """A `settings.workgroup` event of the workgroup scope as the hub holds it, numbered next; `(scope_seq, ID)`. The
    hub reads only its number, kind and ID (the body is sealed)."""
    desk = checkpoints.outbox.desk
    scope, event = wg or desk.wg, uuid7()
    desk.execute(
        "INSERT INTO hub.event (scope_id, scope_seq, id, scope, org_id, wg_id, author_id, author_kind, kind, ref,"
        " epoch, ts, lh, header_text, ct, sig, size, received_at) SELECT %s, COALESCE(max(scope_seq), 0) + 1, %s,"
        " 'wg', %s,"
        " %s, %s, 'user', 'settings.workgroup', '', 1, now(), 0, '', '', %s, 0, now() FROM hub.event"
        " WHERE scope_id = %s",
        scope,
        event,
        desk.org,
        scope,
        checkpoints.scene.writer.id,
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
    assert error(scene_.reader.browser.get(path(checkpoints))) == (200, {"constraints": None, "newest_seq": 0})
    status, kept = publish(checkpoints, body())
    assert status == 200, kept
    assert kept == {
        **body(),
        "published_kind": "user",
        "published_by": scene_.writer.id,
        "published_at": kept["published_at"],
        "current": True,
    }
    assert error(scene_.reader.browser.get(path(checkpoints))) == (200, {"constraints": kept, "newest_seq": 0})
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
    assert publish(checkpoints, {**strict, "separate_duties": False}) == MISMATCH
    assert publish(checkpoints, {**strict, "protected_branches": ["main"]}) == MISMATCH
    later, newer = settings_event(checkpoints)
    listed = error(scene_.reader.browser.get(path(checkpoints)))[1]
    assert (listed["newest_seq"], listed["constraints"]["current"]) == (later, False)
    assert publish(checkpoints, strict) == STALE  # the older event once a newer one exists
    status, weaker = publish(checkpoints, body(later, newer))
    assert (status, weaker["current"], weaker["merge_criteria"]) == (200, True, DEFAULTS)
    # the overwritten publication stays in the history (E-66)
    [(kept_before,)] = desk.rows(
        "SELECT count(*) FROM hub.row_history WHERE position('wg_merge_constraints' in table_name) > 0"
        " AND sel_kind = 'wg' AND sel_id = %s",
        scene_.wg,
    )
    assert kept_before == 1
    assert [row[3]["scope_seq"] for row in audit_rows(desk, constraints.AUDIT)] == [first, later]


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


def test_a_device_of_the_workgroup_publishes_and_another_does_not(checkpoints: Checkpoints) -> None:
    scene_, desk = checkpoints.scene, checkpoints.outbox.desk
    seq, event = settings_event(checkpoints)
    status, kept = error(checkpoints.client().put(device_path(checkpoints), json=body(seq, event)))
    assert (status, kept["published_kind"], kept["published_by"]) == (200, "device", scene_.device.id), kept
    assert error(checkpoints.client().put(device_path(checkpoints), json=body(seq, event))) == (200, kept)
    stale = error(checkpoints.client().put(device_path(checkpoints), json=body()))
    assert stale == STALE
    desk.execute(
        "UPDATE hub.wg_device SET unassigned_seq = assigned_seq + 1 WHERE wg_id = %s AND device_id = %s",
        desk.wg,
        scene_.other_device.id,
    )
    refused = error(checkpoints.client(scene_.other_device).put(device_path(checkpoints), json=body(seq, event)))
    assert refused[0] in (403, 404), refused
    [(kind, actor, _target, _detail)] = audit_rows(desk, constraints.AUDIT)
    assert (kind, str(actor)) == ("device", scene_.device.id)


# ---------------------------------------------------------------------------------------------- the check


def request(checkpoints: Checkpoints, number: int, base: str = "develop", head: str = HEAD) -> Pinned:
    """A queued merge request of the hub's own path for pull request `number` of `dfxswiss/agent`."""
    desk, ident = checkpoints.outbox.desk, uuid7()
    desk.execute(
        "INSERT INTO hub.merge_request (id, org_id, wg_id, repo, number, base, head_sha, actor_kind, origin,"
        " policy_version, idempotency_key, state, created_at, updated_at) VALUES (%s, %s, %s, 'dfxswiss/agent', %s, %s,"
        " %s, 'hub', 'auto_merge', 'v1', %s, 'queued', now(), now())",
        ident,
        desk.org,
        desk.wg,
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
        Jsonb({"open": True, **kept}),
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


def test_a_protected_base_and_passed_verdicts_are_never_met(checkpoints: Checkpoints) -> None:
    pull(checkpoints, 41, base="Release/2026")
    keep(checkpoints, protected_branches=["release/*"], separate_duties=True)
    assert check(checkpoints, request(checkpoints, 41, base="Release/2026")) == constraints.PROTECTED  # without case
    assert check(checkpoints, request(checkpoints, 42, base="refs/heads/release/x")) == constraints.PROTECTED
    assert check(checkpoints, request(checkpoints, 43, base="develop")) is None  # separate duties alone hold
    keep(checkpoints, merge_criteria={"passed_verdicts": 1})
    assert check(checkpoints, request(checkpoints, 44)) == constraints.VERDICTS


@pytest.mark.parametrize(
    ("runs", "expected"),
    [
        ([], constraints.NOT_GREEN),  # a head without any check
        ([("status", constraints.checks.HUB_STATUS, "completed", "success")], constraints.NOT_GREEN),  # not a check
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
        "facts_unread",
        "checks_not_green",
        "approvals_missing",
    )
    assert UUID(str(uuid7()))  # the event IDs of the tests are UUIDv7 as the contract asks
