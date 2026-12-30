"""U-HUB-release (timing, ADR-1821 section 9, ADR-1191): both routes of the release approvals answer every call within
the maximum in the hub's process on a real PostgreSQL, and so does the executor's check (`gate.check_merge`), which
reads the hub's own records only: the trusted configuration from memory (`release.trust`) and the mailbox of #1827 by
its primary keys.

Volume: `REQUESTS` release requests of other workgroups and of other pull requests of the scene's workgroup, each with
two approvals, `FACTS` kept facts of other organizations and `KEYS` sign-in and as many dedicated approval passkeys of
other people, beside the scene's release pull request with its facts.
Calls (each `CALLS` times after `WARM`, measured by the auto-fix timing test's timer around the whole ASGI stack):
`GET` of the pull request with `SHOWN` requests; `POST` of a first approval (the request reset outside the timer
before each call), of an idempotent repetition, and of the second approval that orders the merge (request and merge
request reset outside the timer). The executor's check is timed `CALLS` times on a fresh connection, and so is the
background void of a collecting request whose head moved (`stale.sweep_once`, the job `release.facts`, ADR-1821
section 6), each time in a transaction rolled back. `GET` is also timed with the subscriptions the canary's model
access reads (`_offers`), for a workgroup's default of either agent program, in an organization and in an admin's
private one."""

from __future__ import annotations

import time
from functools import partial
from typing import Any

import psycopg
import pytest

from agent_hub.device.features import PROGRAM_RECORDS
from agent_hub.http import limits
from agent_hub.mergepolicy import engine
from agent_hub.merging import requests
from agent_hub.merging.executor import pinned
from agent_hub.merging.policy import Assessment
from agent_hub.release import exception, gate, overview, parts, stale, text
from agent_hub.scheduler import reach
from agent_hub.subscriptions import shared
from tests.platform.hub.autofix.test_autofix_timing import BOUND_SECONDS, Timer, figures, ok
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.contexts.support import NOT_CONTRACT, Checkpoints
from tests.platform.hub.merging.support import grant, repo_id
from tests.platform.hub.merging.test_merge_constraints import keep
from tests.platform.hub.pulls.routes.test_pulls_read_timing import V7
from tests.platform.hub.quiet import quiet
from tests.platform.hub.release.support import (
    HEAD,
    NUMBER,
    check,
    configure_mailbox,
    enroll,
    fingerprint_of,
    forget_gestures,
    named,
    org_role,
    path,
    pull_facts,
    release_text,
    scene_release,
    sign_in_key,
)
from tests.platform.hub.scheduler.test_reach import WALKS, by_default, features
from tests.platform.hub.scheduler.test_reach_admin_private import admin_org, as_private
from tests.platform.hub.scheduler.test_reach_timing import _ADMIN_RELEASES, _RECORDS, RECORDS

pytestmark = pytest.mark.usefixtures("unsigned_records")
"""The records of these tests are inserted by SQL, without a signature."""

CALLS, WARM = 100, 10
REQUESTS, FACTS = 20_000, 5_000
VOLUME = f"""
INSERT INTO hub.release_request (id, request_id, org_id, wg_id, number, base, head, tree, target, seq, text,
  proposal_sig, issued, not_after, state, reason, created_by, created_at, updated_at)
SELECT {V7}, encode(sha256(convert_to(n::text, 'UTF8')), 'hex'), {V7},
  CASE WHEN n %% 2 = 0 THEN %(wg)s::uuid ELSE {V7} END, CASE WHEN n %% 2 = 0 THEN 2000 + n %% 500 ELSE %(number)s END,
  repeat('a', 40), repeat('b', 40), repeat('c', 40), {V7}, n, 'x', 'y', %(now)s, %(now)s, 'void', 'stale_head',
  %(user)s, %(now)s - n * interval '1 second', %(now)s FROM generate_series(1, %(requests)s) n;
INSERT INTO hub.release_approval (id, release_id, org_id, wg_id, person_id, credential_id, fingerprint, signature, at)
SELECT {V7}, r.id, r.org_id, r.wg_id, %(user)s, '\\x01'::bytea,
  'SHA256:' || rpad(k::text, 43, 'A'), 's', %(now)s FROM hub.release_request r, generate_series(1, 2) k;
INSERT INTO hub.release_fact (org_id, number, head_sha, main_sha, read_at)
SELECT {V7}, n, repeat('a', 40), repeat('b', 40), %(now)s FROM generate_series(1, %(facts)s) n;
INSERT INTO hub.core_pull_change (id, org_id, repo_id, number, at, kind, from_value, to_value, cause)
SELECT {V7}, %(org)s, %(repo)s, CASE WHEN n %% 10 = 0 THEN %(number)s ELSE 2000 + n %% 500 END,
  %(now)s - interval '1 day' - n * interval '1 second', CASE WHEN n %% 3 = 0 THEN 'closed' ELSE 'head' END,
  repeat('a', 40), repeat('b', 40), 'read' FROM generate_series(1, %(changes)s) n;
INSERT INTO hub.passkey (credential_id, user_id, public_key, created_at, last_used_at)
SELECT decode(md5('p' || n), 'hex'), {V7}, '\\x04'::bytea || decode(repeat('ab', 64), 'hex'), %(now)s, %(now)s
  FROM generate_series(1, %(keys)s) n;
INSERT INTO hub.approval_passkey (credential_id, user_id, public_key, sign_count, created_at)
SELECT decode(md5('a' || n), 'hex'), {V7}, '\\x04'::bytea || decode(repeat('cd', 64), 'hex'), 0, %(now)s
  FROM generate_series(1, %(keys)s) n;
ANALYZE hub.release_request, hub.release_approval, hub.release_fact, hub.core_pull_change, hub.passkey,
  hub.approval_passkey
"""
SEEDED = (
    "hub.release_request",
    "hub.release_approval",
    "hub.release_fact",
    "hub.core_pull_change",
    "hub.passkey",
    "hub.approval_passkey",
)
KEYS = 100_000
"""Sign-in passkeys and as many dedicated approval passkeys of other people: every statement that counts, verifies or
lists an approval probes both tables by their primary keys (`auth.approval_keys`)."""
CHANGES = 100_000
"""Recorded changes of the reader (`hub.core_pull_change`) of the repository, a tenth of them of the release pull
request, all before the measured request was created: the history probes of ADR-1821 section 6 read past them."""


def _measure(timer: Timer, call: Any, reset: Any = None) -> list[float]:
    for _ in range(WARM):
        if reset:
            reset()
        call()
    found = []
    for _ in range(CALLS):
        if reset:
            reset()
        before = len(timer.seen)
        call()
        found.extend(timer.seen[before:])
    return found


def _volume(
    checkpoints: Checkpoints, owner: psycopg.Connection[Any], migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> tuple[Any, Any, Timer]:
    """The scene with the volume: the writer with a release grant, the device and the timer of the hub's answers."""
    for kind in limits.PER_MINUTE:
        monkeypatch.setitem(limits.PER_MINUTE, kind, 10_000_000)
    hub, scene = checkpoints.outbox.hub, checkpoints.scene
    scene_release(checkpoints)
    writer = scene.writer
    assert grant(checkpoints, writer.id, base="main", release=True)[0] == 200
    _mailbox, device = configure_mailbox(checkpoints)
    for statement in VOLUME.split(";"):
        if statement.strip():
            owner.execute(
                statement,
                {"wg": str(scene.wg), "number": NUMBER, "now": hub.clock(), "user": writer.id}
                | {"requests": REQUESTS, "facts": FACTS, "changes": CHANGES, "keys": KEYS}
                | {"org": checkpoints.outbox.desk.org, "repo": repo_id(checkpoints)},
            )
    quiet(migrated_db, *SEEDED)
    timer = Timer(hub.app.middleware_stack)
    monkeypatch.setattr(hub.app, "middleware_stack", timer)
    return writer, device, timer


CANARY_TABLES = (
    "hub.credential",
    "hub.subscription_use",
    "hub.org",
    "hub.org_member",
    "hub.device",
    "hub.wg",
    "hub.wg_device",
)
"""What the canary's model access reads and `_offers` writes."""


def _offers(checkpoints: Checkpoints, owner: psycopg.Connection[Any], walk: reach.Walk, *, private: bool) -> None:
    """The subscriptions a canary on `walk`, the workgroup's default, may run on: `RECORDS` of the scene's
    organization, or with `private` - the organization is then the writer's private one - as many as the volume bound
    admits (`shared.ADMIN_PRIVATE_LIMIT`), of an organization the writer is an admin of. For the first program further
    subscriptions of the writer released for that organization, for the second one the organization's own further
    records, which a device of it opens."""
    desk = checkpoints.outbox.desk
    by_default(desk, walk)
    if private:
        as_private(desk)
    org = admin_org(desk) if private else desk.org
    values = {"now": desk.hub.clock(), "count": shared.ADMIN_PRIVATE_LIMIT if private else RECORDS}
    if walk.program is None:
        owner.execute(_ADMIN_RELEASES, {**values, "admin": [org], "writer": desk.scene.writer.id})
    else:
        features(desk, PROGRAM_RECORDS, desk.scene.other_device.id)
        owner.execute(_RECORDS, {**values, "owner": org, "kind": walk.own_kind, "owner_kind": "org"})


def _judge(measured: dict[str, list[float]]) -> None:
    for name, durations in measured.items():
        print("ms max/p99/median", name, [round(value, 1) for value in figures(durations)])
    over = {name: [round(v * 1000, 1) for v in found if v >= BOUND_SECONDS] for name, found in measured.items()}
    assert not any(over.values()), {name: found for name, found in over.items() if found}


@pytest.mark.timing
@pytest.mark.usefixtures("two_keys")
def test_every_route_and_the_executor_check_stay_below_the_maximum(
    checkpoints: Checkpoints, owner: psycopg.Connection[Any], migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    writer, device, timer = _volume(checkpoints, owner, migrated_db, monkeypatch)
    hub = checkpoints.outbox.hub
    first, second = enroll(checkpoints, writer.id), sign_in_key(checkpoints, writer.id)  # one key of each table
    release = release_text(hub.clock())
    seq, signed = device.propose(release)
    one, two = first.approve(release), second.approve(release)
    for key in (first, second):  # the sealed signature entries are in the device's mailbox first (device first)
        device.deliver(release, fingerprint_of(key), writer.id)

    def body(key: Any, signature: str) -> dict[str, Any]:
        return {
            "target": str(device.target),
            "seq": seq,
            "text": release,
            "proposal_sig": signed,
            "credential_id": key.credential_id,
            "signature": signature,
        }

    def reset_open() -> None:
        """The request with the first approval only, no merge request (outside the timer, the owner's connection)."""
        owner.execute("ALTER TABLE hub.release_approval DISABLE TRIGGER release_approval_no_change")
        owner.execute(
            "DELETE FROM hub.release_approval WHERE release_id IN (SELECT id FROM hub.release_request WHERE"
            " request_id = %s) AND signature <> %s",
            (_rid(release), one),
        )
        owner.execute("ALTER TABLE hub.release_approval ENABLE TRIGGER release_approval_no_change")
        forget_gestures(owner)
        owner.execute(
            "UPDATE hub.release_request SET state = 'open', merge_request_id = NULL WHERE request_id = %s",
            (_rid(release),),
        )
        owner.execute(  # the order's merge request ended, its key freed for the next order of the same text
            "UPDATE hub.merge_request SET state = 'cancelled', ended_at = now(),"
            " idempotency_key = 'old-' || replace(id::text, '-', '') WHERE state = 'queued'"
        )

    browser = writer.browser
    assert ok(browser.post(path(checkpoints), json=body(first, one)))["count"] == 1
    measured = {
        "GET release-approvals": _measure(
            timer, lambda: ok(browser.get(path(checkpoints), params={"repo": "DFXswiss/agent", "number": NUMBER}))
        ),
        "POST release-approvals (repetition)": _measure(
            timer, lambda: ok(browser.post(path(checkpoints), json=body(first, one), extensions=NOT_CONTRACT))
        ),
        "POST release-approvals (second, orders)": _measure(
            timer,
            lambda: ok(browser.post(path(checkpoints), json=body(second, two), extensions=NOT_CONTRACT)),
            reset_open,
        ),
    }
    gate.relying(hub.config)
    [row] = owner.execute(
        f"SELECT {requests.COLUMNS} FROM hub.merge_request WHERE state = 'queued' AND base = 'main'"
    ).fetchall()
    checks = []
    with hub.pool.connection() as connection:
        for _ in range(CALLS):
            started = time.perf_counter()
            assert gate.check_merge(connection, row, hub.clock()) is None
            checks.append(time.perf_counter() - started)
    measured["executor check"] = checks
    # the background void of ADR-1821 section 6 (`stale.sweep_once`, the job `release.facts`): the scene's collecting
    # request (1/2) whose head moved, among the volume's void requests, voided in a transaction rolled back each time
    reset_open()
    owner.execute(
        "UPDATE hub.release_fact SET head_sha = %s WHERE org_id = %s AND number = %s",
        ("1" * 40, checkpoints.outbox.desk.org, NUMBER),
    )
    sweeps = []
    with hub.pool.connection() as connection:
        for _ in range(CALLS):
            with connection.transaction(force_rollback=True):
                started = time.perf_counter()
                assert len(stale.sweep_once(connection, hub.clock())) == 1
                sweeps.append(time.perf_counter() - started)
    measured["background void"] = sweeps
    _judge(measured)


@pytest.mark.timing
@WALKS
@pytest.mark.parametrize("private", [False, True], ids=["organization", "private-organization"])
def test_the_canarys_model_access_stays_below_the_maximum(
    checkpoints: Checkpoints,
    owner: psycopg.Connection[Any],
    migrated_db: HubDatabase,
    monkeypatch: pytest.MonkeyPatch,
    *,
    walk: reach.Walk,
    private: bool,
) -> None:
    """`GET` with `canary.model_access` (ADR-1821 section 13) for a workgroup whose default is the first or the second
    agent program, in an organization and in an admin's private one, each at its volume of subscriptions (`_offers`).
    The access is there only through these, so the answer shows that they were read."""
    writer, _device, timer = _volume(checkpoints, owner, migrated_db, monkeypatch)
    _offers(checkpoints, owner, walk, private=private)
    quiet(migrated_db, *CANARY_TABLES)
    asked = {"repo": "DFXswiss/agent", "number": NUMBER}

    def read() -> None:
        answer = ok(writer.browser.get(path(checkpoints), params=asked))
        assert answer["canary"] == {"model_access": True, "created": []}

    _judge({"GET release-approvals (canary)": _measure(timer, read)})


PAGE_VOLUME = f"""
INSERT INTO hub.core_check (id, org_id, repo_id, head_sha, kind, workflow, name, status, conclusion, github_id, read_at)
SELECT {V7}, %(org)s, %(repo)s, encode(sha256(convert_to((n / 100)::text, 'UTF8')), 'hex')::char(40), 'check_run',
  'ci', 'job ' || n %% 100, 'completed', 'success', n, %(now)s FROM generate_series(1, %(checks)s) n;
INSERT INTO hub.core_check (id, org_id, repo_id, head_sha, kind, workflow, name, status, conclusion, github_id, read_at)
SELECT {V7}, %(org)s, %(repo)s, %(head)s, 'check_run', 'platform', 'job ' || n, 'completed',
  CASE WHEN n <= 49 THEN 'failure' ELSE 'success' END, n, %(now)s FROM generate_series(1, 299) n;
INSERT INTO hub.core_pull (id, org_id, repo_id, number, title, author, draft, state, base, head, head_sha, created_at,
  updated_at, class, counted, merge_ready, release, read_at, written_by)
SELECT {V7}, %(org)s, %(repo)s, 10000 + n, 'A change', 'a', false, 'merged', 'develop', 'b' || n, repeat('e', 40),
  %(now)s, %(now)s, 'waiting', false, false, false, %(now)s, 'reconcile' FROM generate_series(1, 5000) n;
UPDATE hub.release_overview SET contained = (SELECT array_agg(10000 + n) FROM generate_series(1, 1000) n),
  contained_total = 1000, required = (SELECT array_agg('job ' || n) FROM generate_series(100, 149) n),
  switches = (SELECT array_agg('switch_' || n) FROM generate_series(1, 80) n),
  migrations = jsonb_build_object('hub', (SELECT jsonb_agg('20261224093006_name_' || n) FROM generate_series(1, 100) n),
  'runner', '[]'::jsonb) WHERE number = %(number)s;
ANALYZE hub.core_check, hub.core_pull, hub.release_overview
"""


@pytest.mark.timing
def test_the_overview_and_an_exception_stay_below_the_maximum(
    checkpoints: Checkpoints, owner: psycopg.Connection[Any], migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR-1821 section 12: the page's read with 200 titles, 300 checks of the head (49 red and the red release
    gate), 100 migrations, 80 switches and 50 checks GitHub requires, an admin's approval that excepts the 50 red ones
    and orders the merge (request, exception and merge request reset outside the timer), and the
    executor's look at the exception, among 100,000 checks of other heads and 5,000 pull requests. The lists in short
    and the pages of each list (contracts/changes/LISTS-RELEASE.md) are read at the same volume."""
    for kind in limits.PER_MINUTE:
        monkeypatch.setitem(limits.PER_MINUTE, kind, 10_000_000)
    hub, writer = checkpoints.outbox.hub, checkpoints.scene.writer
    scene_release(checkpoints)
    org_role(checkpoints, writer.id, "admin")
    assert grant(checkpoints, writer.id, base="main", release=True)[0] == 200
    keep(checkpoints, merge_criteria={"checks_green": True})
    _mailbox, device = configure_mailbox(checkpoints)
    known = {"org": checkpoints.outbox.desk.org, "repo": repo_id(checkpoints), "number": NUMBER, "head": HEAD}
    for statement in PAGE_VOLUME.split(";"):
        if statement.strip():
            owner.execute(statement, {**known, "now": hub.clock(), "checks": CHANGES})
    quiet(migrated_db, "hub.core_check", "hub.core_pull", "hub.release_overview")
    check(checkpoints, "release gate", "failure", kind="status", workflow="", status="failure")
    pull_facts(checkpoints, gate="failure", checks="failure", red_checks=True)
    red = sorted([*(f"platform / job {n}" for n in range(1, 50)), "release gate"])
    release = release_text(hub.clock())
    seq, signed = device.propose(release)
    key = enroll(checkpoints, writer.id)
    device.deliver(release, fingerprint_of(key), writer.id)
    body = {
        "target": str(device.target),
        "seq": seq,
        "text": release,
        "proposal_sig": signed,
        "credential_id": key.credential_id,
        "signature": key.approve(release),
        "exception": named(red),
    }

    def reset() -> None:
        """No release request, approval or exception and no live merge request (outside the timer, the owner's
        connection)."""
        for table in ("release_exception", "release_approval"):
            owner.execute(f"ALTER TABLE hub.{table} DISABLE TRIGGER {table}_no_change")
            owner.execute(f"DELETE FROM hub.{table}")
            owner.execute(f"ALTER TABLE hub.{table} ENABLE ALWAYS TRIGGER {table}_no_change")
        forget_gestures(owner)
        owner.execute("DELETE FROM hub.release_request")
        owner.execute(
            "UPDATE hub.merge_request SET state = 'cancelled', ended_at = now(),"
            " idempotency_key = 'old-' || replace(id::text, '-', '') WHERE state = 'queued'"
        )

    def order() -> None:
        assert ok(browser.post(path(checkpoints), json=body, extensions=NOT_CONTRACT))["state"] == "ordered"

    timer = Timer(hub.app.middleware_stack)
    monkeypatch.setattr(hub.app, "middleware_stack", timer)
    browser = writer.browser
    asked = {"repo": "DFXswiss/agent", "number": NUMBER}
    page = path(checkpoints).replace("release-approvals", "release-overview")
    answer = ok(browser.get(page, params=asked))
    assert (len(answer["pulls"]), len(answer["checks"]), answer["open"], answer["lock"]) == (
        overview.SHOWN_PULLS,
        300,
        red,
        "checks_red",
    )
    assert answer["exception"] == {"reason": None, "checks": []}
    measured = {
        "GET release-overview": _measure(timer, lambda: ok(browser.get(page, params=asked))),
        "GET release-overview (short)": _measure(
            timer, lambda: ok(browser.get(page, params={**asked, "limit": "10", "conditions": "10"}))
        ),
        **{
            f"GET release-overview ({part}, {limit})": _measure(
                timer, partial(_page_of, browser, page, {**asked, "part": part, "limit": limit})
            )
            for part in parts.PARTS
            for limit in ("10", "200")
        },
        "POST release-approvals (exception of 50, orders)": _measure(timer, order, reset),
    }
    [row] = owner.execute(
        f"SELECT {requests.COLUMNS} FROM hub.merge_request WHERE origin = 'release' AND state = 'queued'"
    ).fetchall()
    blockers = ("checks", "release_gate", "not_mergeable")
    refused = Assessment(False, "", engine.VERSION, None, ("checks",), blockers=blockers)
    looks = []
    with hub.pool.connection() as connection:
        for _ in range(CALLS):
            started = time.perf_counter()
            assert exception.excepted(connection, pinned(row), refused, hub.clock()).passes
            looks.append(time.perf_counter() - started)
    measured["executor exception"] = looks
    _judge(measured)


def _page_of(browser: Any, page: str, params: dict[str, Any]) -> None:
    assert ok(browser.get(page, params=params))["total"] > 0


def _rid(release: str) -> str:
    return text.request_id(release)


@pytest.mark.timing
def test_the_one_approval_that_stores_and_orders_stays_below_the_maximum(
    checkpoints: Checkpoints, owner: psycopg.Connection[Any], migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The live threshold: one call with the person's sign-in passkey stores the request and its approval and creates
    the merge request."""
    assert gate.REQUIRED == 1
    writer, device, timer = _volume(checkpoints, owner, migrated_db, monkeypatch)
    key = sign_in_key(checkpoints, writer.id)
    release = release_text(checkpoints.outbox.hub.clock())
    seq, signed = device.propose(release)
    device.deliver(release, fingerprint_of(key), writer.id)
    body = {
        "target": str(device.target),
        "seq": seq,
        "text": release,
        "proposal_sig": signed,
        "credential_id": key.credential_id,
        "signature": key.approve(release),
    }

    def reset() -> None:
        """No request of this text and no live merge request (outside the timer, the owner's connection)."""
        found = "(SELECT id FROM hub.release_request WHERE request_id = %s)"
        owner.execute("ALTER TABLE hub.release_approval DISABLE TRIGGER release_approval_no_change")
        owner.execute(f"DELETE FROM hub.release_approval WHERE release_id IN {found}", (_rid(release),))
        owner.execute("ALTER TABLE hub.release_approval ENABLE TRIGGER release_approval_no_change")
        forget_gestures(owner)
        owner.execute("DELETE FROM hub.release_request WHERE request_id = %s", (_rid(release),))
        owner.execute(
            "UPDATE hub.merge_request SET state = 'cancelled', ended_at = now(),"
            " idempotency_key = 'old-' || replace(id::text, '-', '') WHERE state = 'queued'"
        )

    def order() -> None:
        answer = ok(writer.browser.post(path(checkpoints), json=body, extensions=NOT_CONTRACT))
        assert (answer["state"], answer["count"]) == ("ordered", 1)

    _judge({"POST release-approvals (one, stores and orders)": _measure(timer, order, reset)})
