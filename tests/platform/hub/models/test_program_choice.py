"""U-HUB-models (ADR-1027 section 5, "One choice across both agent programs"): the program the hub chooses.

A new task that names no combination, in a workgroup without an admin-set default, and a subagent that names no model,
of a task whose program the hub chose, take the program of the best free access of both kinds
(`agent_hub.agents.choice`). Every rule is proven for the subscriptions of both programs with the same test (`KINDS`):
the kind under test plays one role, the other kind the other one. The scene's device runs both programs and holds the
organization's credential key; the other device is offline unless a test says otherwise."""

from __future__ import annotations

import dataclasses
import json
import threading
from collections import Counter
from collections.abc import Callable, Iterator
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub.agents import choice, combinations, defaults, hosted_choice, pinning, review2_fallback
from agent_hub.agents.programs import FAMILY_DEFAULTS
from agent_hub.capacity import room
from agent_hub.contexts import watch
from agent_hub.crypto.encoding import format_time
from agent_hub.device.features import (
    ADMIN_PRIVATE,
    CAPACITY_MOVE,
    CHILD_PROGRAM,
    MODEL_ACCESS_ORDER,
    PROGRAM_PERSONAL,
    PROGRAM_RECORDS,
    PROGRAM_SESSIONS,
    SUBAGENT_BESIDE,
    SUBAGENT_RETRY,
    TASK_MODEL,
)
from agent_hub.features import OFF
from agent_hub.models import access as decision
from agent_hub.models import assigned, limits
from agent_hub.models.access import SHARED, facts_of
from agent_hub.monitorops import orchestrator as notice_placement
from agent_hub.monitorops import placement as monitor_placement
from agent_hub.openpulls import store as openpulls
from agent_hub.profiles.model import BUILTIN, ORCHESTRATOR
from agent_hub.scheduler import health, load, reschedule, settings
from agent_hub.scheduler import signals as scheduler_signals
from agent_hub.scheduler.core import Placement
from agent_hub.sessions import child_retry, model_kinds, model_retry, prompts, rechoice, transitions
from agent_hub.sessions.effects import Effects
from agent_hub.sessions.taskstate import TaskRow, lock_task
from agent_hub.tasks import requests
from agent_hub.usage import binding
from agent_runner.github import a38_models
from tests.platform.hub.models.support import Keys, stored_models, verified_only
from tests.platform.hub.models.test_access import (
    LATER,
    T0,
    _account,
    _file,
    _files,
    _further,
    _kind,
    _private_org,
    _read,
    _settings,
    org_further,
)
from tests.platform.hub.models.test_access import _sealed as _written
from tests.platform.hub.models.test_binding import _dfx
from tests.platform.hub.models.test_fallback import _transition as _reported
from tests.platform.hub.models.test_org_program_records import _further as _login
from tests.platform.hub.models.test_org_program_records import _mark, _needs_login
from tests.platform.hub.models.test_pinned import CODEX_LOGIN, FLASH_1214, _desk, _order, _pinned, _put, _record
from tests.platform.hub.models.test_quotas import _grant_operator_subscriptions
from tests.platform.hub.models.test_review2_fallback import _fallbacks
from tests.platform.hub.models.test_review_child import (
    ASTRA,
    CODEX,
    CODEX_RUNTIME,
    FABLE,
    ROOM,
    _accepted,
    _features,
    _gates,
    _record_of,
)
from tests.platform.hub.models.test_review_child_org import _again as _decided_again
from tests.platform.hub.models.test_review_child_org import _holds_key, _no_relay, _org_record, _refuse
from tests.platform.hub.models.test_session_types import _window
from tests.platform.hub.monitor.test_monitor import _checked
from tests.platform.hub.operations import test_task_capture
from tests.platform.hub.operations.test_task_todos import _repo
from tests.platform.hub.orgs.support import insert_platform_entries, new_id
from tests.platform.hub.scheduler import access_cases
from tests.platform.hub.usage.support import window

FIRST, SECOND = "claude_subscription", "openai_subscription"
KINDS = (FIRST, SECOND)
PROGRAM = {FIRST: "claude-code", SECOND: CODEX}
KEYS = {FIRST: "anthropic_api_key", SECOND: "openai_api_key"}
OTHER = {FIRST: SECOND, SECOND: FIRST}
FAMILY = {FIRST: combinations.CLAUDE, SECOND: combinations.OPENAI}
MODEL = {FIRST: "claude-sonnet-5-5", SECOND: "gpt-6.3-astra"}
NO_ROLE = "another-model"
"""A role model no program allows: an organization without a setting gives its tasks the first program's default one."""
RUNS = (
    MODEL_ACCESS_ORDER,
    TASK_MODEL,
    CAPACITY_MOVE,
    SUBAGENT_RETRY,
    CODEX_RUNTIME,
    PROGRAM_RECORDS,
    CHILD_PROGRAM,
)
"""What a device of the current release announces that these rules read."""
both = pytest.mark.parametrize("kind", KINDS)
__all__ = ("_no_relay",)  # the fixture of the records' suite: no central relay serves a record here


@pytest.fixture(autouse=True)
def ready(keys: Keys) -> Iterator[None]:
    settings.bind(keys.hub.config)
    _features(keys, keys.device, *RUNS)
    _desk(keys).online(keys.device, ROOM)
    _desk(keys).offline(keys.issuer)
    _holds_key(keys)
    yield
    settings.unbind()


def _reading(keys: Keys, record: str, owner: str, used: float) -> None:
    """A complete reading: the week unused, so the selection figure is the share left of the five hours."""
    windows = [window("five_hour", used, format_time(LATER)), window("seven_day", 0, format_time(LATER))]
    _read(keys, record, owner, windows, keys.hub.clock())


def _shared(keys: Keys, kind: str, used: float) -> str:
    """A subscription of `kind` that serves the organization's sessions, `used` percent of its five hours used."""
    if kind == FIRST:
        return _further(keys, keys.bill.scene.reader.id, used, fetched=keys.hub.clock())
    record = _login(keys)
    _reading(keys, record, _desk(keys).org, used)
    return record


def _unverified(keys: Keys, kind: str) -> str:
    """An unused subscription of `kind` the organization owns, which a stranger's key signed in its admin's name."""
    return org_further(keys, keys.bill.scene.admin, 0, kind, forged=True)


def _unnamed(keys: Keys, kind: str) -> str:
    """An unused subscription of `kind` the organization owns, whose use names another organization."""
    record = org_further(keys, keys.bill.scene.admin, 0, kind)
    other = json.dumps([new_id()])
    keys.execute("UPDATE hub.subscription_use SET orgs = %s WHERE credential_id = %s", other, record)
    return record


def _released(keys: Keys, kind: str, used: float) -> str:
    """A further subscription of `kind` another member released for the organization, signed by that member."""
    owner = keys.bill.scene.reader.id
    if kind == FIRST:
        return _further(keys, owner, used, fetched=keys.hub.clock())
    record, now = new_id(), keys.hub.clock()
    header, ct, sig = _written(keys, record, owner, kind=kind)
    keys.execute(
        "INSERT INTO hub.credential (id, owner_id, kind, version, epoch, header_text, ct, sig, updated_at, owner_kind,"
        " created_at, is_primary) VALUES (%s, %s, %s, 1, 1, %s, %s, %s, %s, 'user', %s, false)",
        record,
        owner,
        kind,
        header,
        ct,
        sig,
        now,
        now,
    )
    keys.execute(
        "INSERT INTO hub.subscription_use (credential_id, owner_id, pool, orgs, set_at) VALUES (%s, %s, false, %s, %s)",
        record,
        owner,
        json.dumps([keys.org]),
        T0,
    )
    _reading(keys, record, owner, used)
    return record


def _own(keys: Keys, kind: str, used: float) -> str:
    """The creator's own primary subscription of `kind`."""
    writer = keys.bill.scene.writer.id
    _record(keys, writer, kind)
    [(record,)] = keys.rows("SELECT id::text FROM hub.credential WHERE owner_id = %s AND kind = %s", writer, kind)
    if kind == SECOND:
        _reading(keys, record, writer, used)
        return str(record)
    # the primary record of the first program keeps its reading by its owner (`store.reading_of`)
    for name, share in (("five_hour", used), ("seven_day", 0)):
        keys.execute(
            'INSERT INTO hub.quota_snapshot (owner_id, "window", used_percent, resets_at, severity, fetched_at,'
            " device_id) VALUES (%s, %s, %s, %s, NULL, %s, %s)",
            writer,
            name,
            share,
            LATER,
            keys.hub.clock(),
            keys.device.id,
        )
    return str(record)


def _lifted(keys: Keys, record: str) -> None:
    """The limits of `record` end now."""
    keys.execute("UPDATE hub.access_limit SET ended_at = %s WHERE access_key = %s", keys.hub.clock(), record)


def _new(keys: Keys, **request: Any) -> tuple[str, str]:
    """A new task of the writer that names no combination: `(task, main session)`."""
    desk, writer, task = _desk(keys), keys.bill.scene.writer, new_id()
    keys.hub.clock.advance(1)  # after every reading and placement before it
    body = {"task_id": task, "wg_id": desk.wg, "events": desk.task_events(writer, task), **request}
    response = writer.browser.post("/v1/tasks", json=body)
    assert response.status_code == 200, response.text
    session = response.json()["session"]["session_id"]
    keys.bill.scene.sessions[session] = (task, desk.wg)
    return task, session


def _decided(keys: Keys) -> tuple[str, str]:
    """`(program, access kind)` the hub chooses for a new task of the writer now."""
    scene, config = keys.bill.scene, keys.hub.config
    now = keys.hub.clock()
    asked = choice.Asked(UUID(scene.writer.id), UUID(keys.org), UUID(scene.wg), config.platform_root_key, now)
    with keys.hub.pool.connection() as connection:
        found = choice.decide(connection, asked, combinations.FULL_PROGRAMS)
    return found.program, found.kind


def _pin(keys: Keys, task: str) -> tuple[Any, ...]:
    """`(program, access kind, chosen by the hub)` the task keeps."""
    [row] = keys.rows("SELECT agent_program, access_kind, by_hub FROM hub.task_combination WHERE task_id = %s", task)
    return tuple(row)


def _subagent(keys: Keys, parent: str, **request: Any) -> dict[str, Any]:
    """The answer of an accepted `subagent.request` of `parent`, whose child may ask for one itself."""
    ops = keys.bill.meter.ops
    response = ops.register({**ops.request(parent, "subagent.request"), **request})
    assert response.status_code == 200, response.text
    answer = dict(response.json())
    assert answer["state"] == "accepted", answer
    keys.bill.scene.sessions[answer["child_session_id"]] = keys.bill.scene.sessions[parent]
    return answer


def _runs(keys: Keys, session: str) -> tuple[Any, ...]:
    """`(program of its own combination, its model, device)` of a session; None: the task's program."""
    [row] = keys.rows(
        "SELECT c.agent_program, c.model_id, s.device_id::text FROM hub.session s"
        " LEFT JOIN hub.session_combination c ON c.session_id = s.id WHERE s.id = %s",
        session,
    )
    return tuple(row)


def _working(keys: Keys, session: str) -> str:
    _desk(keys).walk(session, "vm_assigning", "prompt_delivering", "working")
    return session


def _limit_key(keys: Keys, kind: str, record: str, access: str) -> str:
    """The key the hub keeps the limits of `record` under: an own one's or the organization's."""
    own = limits.own_key(keys.bill.scene.writer.id, choice.KEY_FAMILY[PROGRAM[kind]])
    return own if access == "own" else record


def _role_model(keys: Keys, model: str) -> None:
    """The organization's model for a task handled by one session (ADR-1012 section 4)."""
    keys.execute(
        "INSERT INTO hub.org_task_handling (org_id, orchestrator_model, executor_model, session_model,"
        " default_handling, set_by, set_at) VALUES (%s, %s, %s, %s, 'session', %s, %s)",
        keys.org,
        FABLE,
        MODEL[FIRST],
        model,
        keys.bill.scene.admin.id,
        keys.hub.clock(),
    )


def _week_used(keys: Keys, kind: str, record: str, access: str) -> None:
    """The newest reading of `record` names a used-up week of the family of the first program's `MODEL`."""
    if access == "own" and kind == FIRST:  # its reading is kept by its owner (`_own`)
        keys.execute(
            'INSERT INTO hub.quota_snapshot (owner_id, "window", used_percent, resets_at, severity, fetched_at,'
            " device_id) SELECT owner_id, 'weekly:Sonnet', 100, resets_at, NULL, fetched_at, device_id"
            " FROM hub.quota_snapshot WHERE owner_id = %s AND \"window\" = 'seven_day'",
            keys.bill.scene.writer.id,
        )
        return
    week = json.dumps([window("weekly:Sonnet", 100, format_time(LATER))])
    keys.execute(
        "UPDATE hub.subscription_quota SET windows = windows || %s::jsonb WHERE credential_id = %s", week, record
    )


def _refused(keys: Keys, record: str, *devices: Any) -> None:
    """The runner of each of `devices` refused `record` lately."""
    now = keys.hub.clock()
    for device in devices:
        keys.execute(
            "INSERT INTO hub.access_limit (id, access_key, kind, at, org_id, session_id, device_id, created_at)"
            " VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
            new_id(),
            record,
            limits.RUNNER_REFUSED,
            now,
            keys.org,
            new_id(),
            device.id,
            now,
        )


def _unblocked(keys: Keys, record: str) -> None:
    """A reading just ended a block of `record`, and no request on it was answered since: it is on probation."""
    _mark(keys, record, limits.BLOCKED, until=None)
    keys.execute(
        "UPDATE hub.access_limit l SET ended_at = %s, ended_by = %s, identity = c.version::text"
        " FROM hub.credential c WHERE c.id::text = l.access_key AND l.access_key = %s",
        keys.hub.clock(),
        limits.ENDED_BY_READING,
        record,
    )


def _without_devices(keys: Keys) -> None:
    keys.execute("UPDATE hub.wg_device SET unassigned_seq = assigned_seq WHERE wg_id = %s", keys.bill.scene.wg)


def _together(keys: Keys, count: int) -> list[str]:
    """`count` new tasks of the writer, created at the same time."""
    desk, writer = _desk(keys), keys.bill.scene.writer
    keys.hub.clock.advance(1)  # as `_new`
    tasks = [new_id() for _ in range(count)]
    bodies = [{"task_id": task, "wg_id": desk.wg, "events": desk.task_events(writer, task)} for task in tasks]
    barrier = threading.Barrier(count)
    codes: list[int] = []
    errors: list[BaseException] = []

    def create(body: dict[str, Any]) -> None:
        try:
            barrier.wait(10)
            codes.append(writer.browser.post("/v1/tasks", json=body).status_code)
        except BaseException as error:
            errors.append(error)

    threads = [threading.Thread(target=create, args=(body,)) for body in bodies]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert errors == []
    assert codes == [200] * count
    return tasks


def _one_vm_per_task(keys: Keys) -> None:
    """The scene's workgroup is a test workgroup (ADR-112)."""
    keys.execute(
        "INSERT INTO hub.wg_vm_policy (wg_id, vm_per_task, set_by, set_at) VALUES (%s, true, %s, %s)",
        keys.bill.scene.wg,
        keys.bill.scene.writer.id,
        keys.hub.clock(),
    )


# --- a new task ---


@both
def test_a_new_task_takes_the_program_of_the_best_free_subscription(keys: Keys, kind: str) -> None:
    best = _shared(keys, kind, 10)
    _shared(keys, OTHER[kind], 60)
    task, session = _new(keys)
    assert _pin(keys, task) == (PROGRAM[kind], "subscription", True)
    assert _order(keys, session)[:3] == ("subscription", SHARED, best)


@both
@pytest.mark.parametrize("dfx", [False, True])
@pytest.mark.parametrize("why", ["unverified", "unnamed"])
def test_a_subscription_that_serves_nobody_alone_takes_no_part(keys: Keys, kind: str, dfx: bool, why: str) -> None:
    """A record the hub's verdict does not verify, or whose use does not name the organization that owns it, serves no
    session, so it decides neither the program nor the access kind: DFX access stays where the organization has nothing
    else."""
    if dfx:
        _dfx(keys)
        _features(keys, keys.device, *RUNS)
    (_unverified if why == "unverified" else _unnamed)(keys, kind)
    task, _session = _new(keys)
    assert _pin(keys, task) == (PROGRAM[FIRST], "platform" if dfx else "subscription", True)


@both
@pytest.mark.parametrize("why", ["unverified", "unnamed"])
def test_a_subscription_that_serves_nobody_never_wins_over_one_of_the_other_program(
    keys: Keys, kind: str, why: str
) -> None:
    (_unverified if why == "unverified" else _unnamed)(keys, kind)
    valid = _shared(keys, OTHER[kind], 90)
    task, session = _new(keys)
    assert _pin(keys, task) == (PROGRAM[OTHER[kind]], "subscription", True)
    assert _order(keys, session)[:3] == ("subscription", SHARED, valid)


@both
def test_a_subscription_another_member_released_counts_as_the_walk_reads_it(keys: Keys, kind: str) -> None:
    """A member's released subscription of either program serves like one of the organization. Only a device that
    announced `model.program_personal` opens one of the second: without it neither the walk nor the choice counts it,
    so no task takes a program for a record its session never gets."""
    released = _released(keys, kind, 10)
    held = _shared(keys, OTHER[kind], 60)
    task, session = _new(keys)
    assert _pin(keys, task) == (PROGRAM[FIRST], "subscription", True)
    assert _order(keys, session)[:3] == ("subscription", SHARED, released if kind == FIRST else held)
    _features(keys, keys.device, *RUNS, PROGRAM_PERSONAL)
    task, session = _new(keys)
    assert _pin(keys, task) == (PROGRAM[kind], "subscription", True)
    assert _order(keys, session)[:3] == ("subscription", SHARED, released)


@both
def test_a_subagent_takes_a_subscription_another_member_released(keys: Keys, kind: str) -> None:
    """The child goes only to a device that opens the released record (`Combination.needs`)."""
    mine = _shared(keys, OTHER[kind], 10)
    _task, session = _new(keys)
    _working(keys, session)
    _mark(keys, mine)
    released = _released(keys, kind, 0)
    _features(keys, keys.device, *RUNS, PROGRAM_PERSONAL)
    child = _subagent(keys, session)["child_session_id"]
    assert _runs(keys, child) == (PROGRAM[kind], None, keys.device.id)
    assert _order(keys, child)[:3] == ("subscription", SHARED, released)


@pytest.mark.parametrize("why", ["valid", "unverified", "unnamed"])
def test_a_login_of_an_admins_organization_takes_part_only_when_it_serves(keys: Keys, why: str) -> None:
    """The second program's login of an organization the creator is an admin of serves their private organization
    (ADR-1907) by the same verdict and the same use."""
    scene = keys.bill.scene
    promoted = "UPDATE hub.org_member SET role = 'admin' WHERE org_id = %s AND principal_id = %s"
    keys.execute(promoted, keys.org, scene.writer.id)
    private = _private_org(keys, keys.device)
    _features(keys, keys.device, *RUNS, ADMIN_PRIVATE)
    if why == "valid":
        org_further(keys, scene.admin, 0, SECOND)
    else:
        (_unverified if why == "unverified" else _unnamed)(keys, SECOND)
    [(wg,)] = keys.rows("SELECT default_wg FROM hub.org WHERE id = %s", private)
    root, now = keys.hub.config.platform_root_key, keys.hub.clock()
    asked = choice.Asked(UUID(scene.writer.id), UUID(private), wg, root, now, admin_on=True)
    with keys.hub.pool.connection() as connection:
        found = choice.decide(connection, asked, combinations.FULL_PROGRAMS)
    assert (found.program, found.kind) == (PROGRAM[SECOND if why == "valid" else FIRST], "subscription")


@pytest.mark.parametrize(
    ("kind", "apart"), [(FIRST, None), (FIRST, "key"), (SECOND, None), (SECOND, "key"), (SECOND, "program")]
)
def test_an_admins_subscription_takes_part_only_where_one_device_can_do_all_of_it(
    keys: Keys, kind: str, apart: str | None
) -> None:
    """ADR-1907: a subscription of the organization the creator is an admin of serves their private organization on a
    device that admits it, and the same device has to open it and run its program. Two devices that each do a part of it
    (`apart`: what the admitting one lacks and the other one has) run no session on it."""
    scene = keys.bill.scene
    promoted = "UPDATE hub.org_member SET role = 'admin' WHERE org_id = %s AND principal_id = %s"
    keys.execute(promoted, keys.org, scene.writer.id)
    private = _private_org(keys, keys.device)
    [(wg,)] = keys.rows("SELECT default_wg FROM hub.org WHERE id = %s", private)
    keys.execute("INSERT INTO hub.wg_device (wg_id, device_id, assigned_seq) VALUES (%s, %s, 0)", wg, keys.issuer.id)
    keys.execute(
        "INSERT INTO hub.org_member (org_id, principal_id, kind, role, joined_seq) VALUES (%s, %s, 'device', 'device',"
        " 0)",
        private,
        keys.issuer.id,
    )
    _own(keys, OTHER[kind], 90)
    _settings(keys, own_to_dfx=True)
    org_further(keys, scene.admin, 0, kind)
    lacks = (CODEX_RUNTIME,) if apart == "program" else ()
    _features(keys, keys.device, *(name for name in RUNS if name not in lacks), ADMIN_PRIVATE)
    if apart == "key":
        keys.execute("DELETE FROM hub.key_wrap WHERE scope = 'cred' AND recipient_id = %s", keys.device.id)
    _features(keys, keys.issuer, *RUNS)
    _desk(keys).online(keys.issuer, ROOM)
    root, now = keys.hub.config.platform_root_key, keys.hub.clock()
    asked = choice.Asked(UUID(scene.writer.id), UUID(private), wg, root, now, admin_on=True)
    with keys.hub.pool.connection() as connection:
        found = choice.decide(connection, asked, combinations.FULL_PROGRAMS)
    assert (found.program, found.kind) == (PROGRAM[OTHER[kind] if apart else kind], "subscription")


def test_equal_subscriptions_of_both_programs_share_the_tasks(keys: Keys) -> None:
    """Placements count across both kinds: with equal figures each task goes to the one with fewer of them."""
    records = {_shared(keys, kind, 10) for kind in KINDS}
    pins, chosen = Counter[str](), Counter[str]()
    for _ in range(6):
        task, session = _new(keys)
        pins[_pin(keys, task)[0]] += 1
        chosen[_order(keys, session)[2]] += 1
    assert pins == dict.fromkeys(PROGRAM.values(), 3)
    assert chosen == dict.fromkeys(records, 3)


@both
@pytest.mark.parametrize("why", ["limit", "reading", "login", "deferred"])
def test_a_subscription_that_cannot_serve_yields_to_the_other_program(keys: Keys, kind: str, why: str) -> None:
    out = _shared(keys, kind, 100 if why == "reading" else 0)
    if why == "limit":
        _mark(keys, out)
    elif why == "login":
        _needs_login(keys, out)
    elif why == "deferred":
        _mark(keys, out, limits.DEFERRED)
    _shared(keys, OTHER[kind], 90)
    task, _session = _new(keys)
    assert _pin(keys, task) == (PROGRAM[OTHER[kind]], "subscription", True)


@both
def test_with_nothing_free_the_subscription_released_first_decides(keys: Keys, kind: str) -> None:
    _mark(keys, _shared(keys, kind, 10), until=timedelta(hours=1))
    _mark(keys, _shared(keys, OTHER[kind], 10), until=timedelta(hours=3))
    task, _session = _new(keys)
    assert _pin(keys, task) == (PROGRAM[kind], "subscription", True)


@both
@pytest.mark.parametrize("until", [None, timedelta(hours=1)])
def test_a_tie_of_the_releases_goes_by_the_record_and_never_by_the_program(
    keys: Keys, kind: str, until: timedelta | None
) -> None:
    """Released at the same time or at an unknown one: the smallest ID, whichever program it belongs to."""
    records = {_shared(keys, found, 10): found for found in (kind, OTHER[kind])}
    for record in records:
        _mark(keys, record, until=until)
    task, _session = _new(keys)
    assert _pin(keys, task) == (PROGRAM[records[min(records)]], "subscription", True)


@both
def test_an_unknown_release_comes_after_a_known_one_and_a_refused_one_never(keys: Keys, kind: str) -> None:
    unknown = _shared(keys, kind, 10)
    known = _shared(keys, OTHER[kind], 10)
    _mark(keys, unknown, until=None)
    _mark(keys, known, until=timedelta(hours=9))
    task, _session = _new(keys)
    assert _pin(keys, task) == (PROGRAM[OTHER[kind]], "subscription", True)
    _lifted(keys, known)
    _needs_login(keys, known)
    task, _session = _new(keys)
    assert _pin(keys, task) == (PROGRAM[kind], "subscription", True)


@both
@pytest.mark.parametrize("access", ["shared", "own"])
@pytest.mark.parametrize("refused", [True, False])
def test_a_subscription_that_refuses_the_tasks_model_yields_to_the_other_program(
    keys: Keys, kind: str, access: str, refused: bool
) -> None:
    """The refusal of the model the session would run excludes the subscription as in the access decision; one of
    another model excludes nothing."""
    _role_model(keys, MODEL[kind])
    held = _own if access == "own" else _shared
    out = _limit_key(keys, kind, held(keys, kind, 0), access)
    _mark(keys, out, limits.REFUSED_MODEL, model=MODEL[kind] if refused else "another-model")
    held(keys, OTHER[kind], 90)
    task, _session = _new(keys)
    assert _pin(keys, task) == (PROGRAM[OTHER[kind] if refused else kind], "subscription", True)


@both
@pytest.mark.parametrize("access", ["shared", "own"])
def test_the_end_of_a_refused_model_is_a_release_like_every_other_one(keys: Keys, kind: str, access: str) -> None:
    _role_model(keys, MODEL[kind])
    held = _own if access == "own" else _shared
    out = _limit_key(keys, kind, held(keys, kind, 0), access)
    other = _limit_key(keys, OTHER[kind], held(keys, OTHER[kind], 0), access)
    _mark(keys, out, limits.REFUSED_MODEL, until=timedelta(hours=1), model=MODEL[kind])
    _mark(keys, other, until=timedelta(hours=3))
    task, _session = _new(keys)
    assert _pin(keys, task) == (PROGRAM[kind], "subscription", True)
    # used up as well until later than the other one: its own release counts
    _mark(keys, out, until=timedelta(hours=9))
    task, _session = _new(keys)
    assert _pin(keys, task) == (PROGRAM[OTHER[kind]], "subscription", True)


@both
@pytest.mark.parametrize("access", ["shared", "own"])
@pytest.mark.parametrize("until", [timedelta(hours=1), None])
def test_a_used_up_subscription_is_released_by_its_limit_whatever_model_it_refuses(
    keys: Keys, kind: str, access: str, until: timedelta | None
) -> None:
    """As in the access decision (`access.own_step`, `access.candidates`): a refusal of the model neither moves the
    release of a used-up subscription nor makes an unknown one known."""
    _role_model(keys, MODEL[kind])
    held = _own if access == "own" else _shared
    out = _limit_key(keys, kind, held(keys, kind, 0), access)
    other = _limit_key(keys, OTHER[kind], held(keys, OTHER[kind], 0), access)
    _mark(keys, out, until=until)
    _mark(keys, out, limits.REFUSED_MODEL, until=timedelta(hours=2 if until is None else 9), model=MODEL[kind])
    _mark(keys, other, until=timedelta(hours=3))
    task, _session = _new(keys)
    assert _pin(keys, task) == (PROGRAM[OTHER[kind] if until is None else kind], "subscription", True)


@both
@pytest.mark.parametrize("access", ["shared", "own"])
def test_a_refusal_of_the_model_a_session_without_a_named_one_runs_counts(keys: Keys, kind: str, access: str) -> None:
    """The family's default runs by name in the second program, so its refusal excludes the subscription as in the
    access decision; the default of a first-program subscription has no name a refusal could hold."""
    _role_model(keys, NO_ROLE)
    default = FAMILY_DEFAULTS.get(FAMILY[kind])
    held = _own if access == "own" else _shared
    out = _limit_key(keys, kind, held(keys, kind, 0), access)
    _mark(keys, out, limits.REFUSED_MODEL, model=default or MODEL[kind])
    held(keys, OTHER[kind], 90)
    task, _session = _new(keys)
    assert _pin(keys, task) == (PROGRAM[OTHER[kind] if default else kind], "subscription", True)


@both
@pytest.mark.parametrize("access", ["shared", "own"])
def test_the_creators_default_model_counts_only_where_a_session_runs_it(keys: Keys, kind: str, access: str) -> None:
    """It is a preference within the first program (`access.PROGRAM_MODELS`): a session of the second one never runs
    it, so its refusal excludes no subscription there."""
    model = {FIRST: MODEL[FIRST], SECOND: ASTRA}[kind]
    _role_model(keys, NO_ROLE)
    _settings(keys, model=model)
    held = _own if access == "own" else _shared
    out = _limit_key(keys, kind, held(keys, kind, 0), access)
    _mark(keys, out, limits.REFUSED_MODEL, model=model)
    held(keys, OTHER[kind], 90)
    task, _session = _new(keys)
    assert _pin(keys, task) == (PROGRAM[OTHER[kind] if kind == FIRST else kind], "subscription", True)


API_KEY_ONLY = "gpt-5.2-codex"
"""A model of the second program's family that runs only on an API key (`programs.FAMILY_MODELS`): its provider refuses
it for a subscription login."""


@pytest.mark.parametrize("access", ["shared", "own"])
def test_a_role_model_the_subscription_refuses_is_passed_over_as_in_the_access_decision(
    keys: Keys, access: str
) -> None:
    """Review 1 of #3768: the choice asked for the model a session of the second program would run on its subscription
    without the access kind (`choice._models`), so a role model only its API key runs counted as that session's model,
    while the access decision passes it over and runs the family's default there (`access.facts_of`,
    `programs.session_model` with the kind). A refusal of the role model then barred a subscription no session would
    run it on, and a refusal of the default the session does run there barred nothing. Both now count as the access
    decision reads them."""
    _role_model(keys, API_KEY_ONLY)
    held = _own if access == "own" else _shared
    out = _limit_key(keys, SECOND, held(keys, SECOND, 0), access)
    held(keys, FIRST, 90)
    # a refusal of the role model bars nothing: no session runs it on the subscription
    _mark(keys, out, limits.REFUSED_MODEL, model=API_KEY_ONLY)
    task, _session = _new(keys)
    assert _pin(keys, task) == (PROGRAM[SECOND], "subscription", True)
    # a refusal of the family's default, which a session runs there in its place, bars the subscription
    _mark(keys, out, limits.REFUSED_MODEL, model=FAMILY_DEFAULTS[FAMILY[SECOND]])
    task, _session = _new(keys)
    assert _pin(keys, task) == (PROGRAM[FIRST], "subscription", True)


@both
@pytest.mark.parametrize("access", ["shared", "own"])
def test_a_used_up_week_of_the_tasks_model_counts_as_in_the_access_decision(keys: Keys, kind: str, access: str) -> None:
    """It uses up a subscription of the organization for that model, and an own one only for a model somebody requires,
    which a role model is not. No model of the second program has a week of its own, so such a week counts for none."""
    _role_model(keys, MODEL[kind])
    held = _own if access == "own" else _shared
    _week_used(keys, kind, held(keys, kind, 0), access)
    held(keys, OTHER[kind], 90)
    task, _session = _new(keys)
    leaves = kind == FIRST and access == "shared"
    assert _pin(keys, task) == (PROGRAM[OTHER[kind] if leaves else kind], "subscription", True)


@both
def test_the_sessions_and_the_waiting_tasks_come_from_one_read(
    keys: Keys, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    """One statement counts both (`assigned.COUNT`), so a task placed meanwhile is never in both counts or in none."""
    record = _shared(keys, kind, 10)
    _shared(keys, OTHER[kind], 60)
    _task, placed = _new(keys)
    assert _order(keys, placed)[2] == record
    _desk(keys).offline(keys.device)
    _new(keys)
    reads: list[dict[str, assigned.Used]] = []
    sessions = assigned.sessions

    def read(*args: Any) -> dict[str, assigned.Used]:
        reads.append(sessions(*args))
        return reads[-1]

    monkeypatch.setattr(assigned, "sessions", read)
    _decided(keys)
    [found] = [used for used in reads if record in used]
    assert (found[record].count, found[record].waiting) == (2, 1)


# --- tasks that wait for their first placement ---


@pytest.mark.parametrize("access", ["shared", "own", "api_key"])
def test_tasks_created_before_the_first_placement_share_equal_accesses(keys: Keys, access: str) -> None:
    for kind in KINDS:
        if access == "api_key":
            _holds(keys, kind, access)
        else:
            (_own if access == "own" else _shared)(keys, kind, 10)
    _desk(keys).offline(keys.device)
    pins = Counter(_pin(keys, _new(keys)[0])[0] for _ in range(4))
    assert pins == dict.fromkeys(PROGRAM.values(), 2)


@pytest.mark.parametrize("access", ["shared", "own", "api_key"])
def test_simultaneous_creations_share_equal_accesses(keys: Keys, access: str) -> None:
    """Each choice sees the tasks of the choices before it (`choice._in_turn`): never both on one of two equal ones."""
    for kind in KINDS:
        if access == "api_key":
            _holds(keys, kind, access)
        else:
            (_own if access == "own" else _shared)(keys, kind, 10)
    _desk(keys).offline(keys.device)
    for _ in range(3):
        pins = Counter(_pin(keys, task)[0] for task in _together(keys, 2))
        assert pins == dict.fromkeys(PROGRAM.values(), 1)


@both
@pytest.mark.parametrize("unproven", [True, False])
def test_a_waiting_task_is_the_next_try_of_a_subscription_on_probation(keys: Keys, kind: str, unproven: bool) -> None:
    """A subscription a reading just unblocked takes one session until a request on it is answered
    (`limits.PROBATION_SPACING`): the task that waits for it is that one, so the next one takes the other program,
    although the first subscription is the freer one. A subscription that was never blocked takes all three."""
    record = _shared(keys, kind, 10)
    _shared(keys, OTHER[kind], 80)
    if unproven:
        _unblocked(keys, record)
    with keys.hub.pool.connection() as connection:
        assert set(limits.probation(connection, [record], keys.hub.clock())) == ({record} if unproven else set())
    _desk(keys).offline(keys.device)
    expected = {PROGRAM[kind]: 1, PROGRAM[OTHER[kind]]: 1} if unproven else {PROGRAM[kind]: 2}
    assert Counter(_pin(keys, task)[0] for task in _together(keys, 2)) == expected
    # the first one still waits: a later task finds it so as well
    task, _session = _new(keys)
    assert _pin(keys, task)[0] == PROGRAM[OTHER[kind] if unproven else kind]


@both
def test_a_waiting_choice_ends_with_its_placement_or_its_session(keys: Keys, kind: str) -> None:
    """A task counts as a waiting choice only until its first order: a retry of it that waits again counts nowhere a
    second time, and neither does a task whose only session ended or a captured one, which has no session."""
    record = _shared(keys, kind, 10)
    _shared(keys, OTHER[kind], 90)

    def waiting() -> dict[str, int]:
        with keys.hub.pool.connection() as connection:
            return assigned.waiting(connection, [record])

    _task, placed = _new(keys)
    assert _order(keys, placed)[2] == record
    assert waiting() == {}
    keys.execute("UPDATE hub.session SET device_id = NULL WHERE id = %s", placed)  # a further attempt that waits
    assert waiting() == {}
    _desk(keys).offline(keys.device)
    _task, session = _new(keys)
    assert waiting() == {record: 1}
    keys.execute("UPDATE hub.session SET state = 'stopped', ended_at = %s WHERE id = %s", keys.hub.clock(), session)
    assert waiting() == {}
    writer, task = keys.bill.scene.writer, new_id()
    response = _desk(keys).create(writer, task, events=_desk(keys).task_events(writer, task)[:1])
    assert response.status_code == 200, response.text
    assert keys.rows("SELECT access_key FROM hub.task_combination WHERE task_id = %s", task) == [(record,)]
    assert waiting() == {}


@both
def test_a_repeated_request_keeps_the_model_of_the_default_it_was_created_with(keys: Keys, kind: str) -> None:
    """The first request took the model of the admin's default: the same request after that default changed is still
    the same, and one that names another model is not. A task whose model the request named does not become the same
    request without it."""
    family = "openai" if kind == SECOND else "claude"
    default = {"agent_program": PROGRAM[kind], "provider_family": family, "access_kind": "subscription"}
    # another model the subscription runs than the one the default named first (`MODEL`)
    other = {SECOND: "gpt-6.2-sol", FIRST: FABLE}[kind]
    assert _put(keys, {**default, "model_id": MODEL[kind]}).status_code == 200
    writer, desk = keys.bill.scene.writer, _desk(keys)
    bodies: list[dict[str, Any]] = []
    choices: tuple[dict[str, str], ...] = ({}, {"model_id": MODEL[kind]})
    for named in choices:
        task = new_id()
        bodies.append({"task_id": task, "wg_id": desk.wg, "events": desk.task_events(writer, task), **named})
        assert writer.browser.post("/v1/tasks", json=bodies[-1]).status_code == 200
    implicit, explicit = bodies
    assert _put(keys, {**default, "model_id": other}).status_code == 200
    again = writer.browser.post("/v1/tasks", json=implicit)
    assert again.status_code == 200, again.text
    assert again.json()["replayed"] is True
    assert again.json()["task"]["combination"]["model_id"] == MODEL[kind]
    assert writer.browser.post("/v1/tasks", json={**implicit, "model_id": other}).status_code == 409
    assert writer.browser.post("/v1/tasks", json=explicit).json()["replayed"] is True
    unnamed = {name: value for name, value in explicit.items() if name != "model_id"}
    assert writer.browser.post("/v1/tasks", json=unnamed).status_code == 409


def test_without_any_access_the_task_runs_the_first_program(keys: Keys) -> None:
    task, _session = _new(keys)
    assert _pin(keys, task) == (PROGRAM[FIRST], "subscription", True)


@both
@pytest.mark.parametrize("crossing", [False, True])
def test_an_own_subscription_of_either_program_comes_first_by_the_same_rule(
    keys: Keys, kind: str, crossing: bool
) -> None:
    """Without the crossing the organization's never serve an owner who holds an own one; with it the better one of
    the organization, of either program, wins only by a higher figure."""
    _settings(keys, own_to_dfx=crossing)
    _own(keys, kind, 50)
    _shared(keys, OTHER[kind], 10)
    task, session = _new(keys)
    expected = OTHER[kind] if crossing else kind
    assert _pin(keys, task) == (PROGRAM[expected], "subscription", True)
    assert _order(keys, session)[1] == ("shared" if crossing else "own")


@both
def test_an_equal_subscription_of_the_organization_never_replaces_the_own_one(keys: Keys, kind: str) -> None:
    _settings(keys, own_to_dfx=True)
    _own(keys, kind, 50)
    _shared(keys, OTHER[kind], 50)
    task, session = _new(keys)
    assert _pin(keys, task) == (PROGRAM[kind], "subscription", True)
    assert _order(keys, session)[1] == "own"


def test_two_own_subscriptions_share_the_tasks(keys: Keys) -> None:
    for kind in KINDS:
        _own(keys, kind, 10)
    pins = Counter(_pin(keys, _new(keys)[0])[0] for _ in range(4))
    assert pins == dict.fromkeys(PROGRAM.values(), 2)


@both
def test_an_own_login_of_an_account_the_organization_holds_does_not_keep_the_organizations_away(
    keys: Keys, kind: str
) -> None:
    """It serves from the organization, for either program (`opening.yields_on`), so without the crossing it
    neither decides the program nor bars the organization's better subscription of the other one."""
    own, held = _own(keys, kind, 0), _shared(keys, kind, 60)
    better = _shared(keys, OTHER[kind], 10)
    assert _decided(keys) == (PROGRAM[kind], "subscription")  # of another account it comes first
    _account(keys, own, held)
    task, session = _new(keys)
    assert _pin(keys, task) == (PROGRAM[OTHER[kind]], "subscription", True)
    assert _order(keys, session)[:3] == ("subscription", SHARED, better)


@both
def test_an_own_subscription_that_needs_a_login_does_not_keep_the_organizations_away(keys: Keys, kind: str) -> None:
    _needs_login(keys, _own(keys, kind, 0))
    _shared(keys, OTHER[kind], 50)
    task, _session = _new(keys)
    assert _pin(keys, task) == (PROGRAM[OTHER[kind]], "subscription", True)


@both
@pytest.mark.parametrize("preference", ["auto", "api_key"])
def test_an_own_api_key_of_either_program_counts_alike(keys: Keys, kind: str, preference: str) -> None:
    _settings(keys, preference)
    _shared(keys, OTHER[kind], 0)  # the organization's subscriptions come after an own key for `auto` too
    _record(keys, keys.bill.scene.writer.id, KEYS[kind])
    task, session = _new(keys)
    assert _pin(keys, task) == (PROGRAM[kind], "api_key", True)
    assert _order(keys, session)[:2] == ("api_key", "own")
    # with a key of the other program as well, the one with fewer live sessions
    _record(keys, keys.bill.scene.writer.id, KEYS[OTHER[kind]])
    task, _session = _new(keys)
    assert _pin(keys, task) == (PROGRAM[OTHER[kind]], "api_key", True)


@both
def test_two_api_keys_without_a_session_go_by_the_record(keys: Keys, kind: str) -> None:
    """The tie of the keys names no program: the smallest ID of the two records."""
    writer = keys.bill.scene.writer.id
    _settings(keys, "api_key")
    for found in (kind, OTHER[kind]):
        _record(keys, writer, KEYS[found])
    held = dict(keys.rows("SELECT id::text, kind FROM hub.credential WHERE owner_id = %s", writer))
    [expected] = [found for found in KINDS if KEYS[found] == held[min(held)]]
    assert _decided(keys) == (PROGRAM[expected], "api_key")


def _holds(keys: Keys, kind: str, access: str) -> None:
    """The creator holds an own access of the program of `kind`."""
    if access == "subscription":
        _own(keys, kind, 0)
    else:
        _record(keys, keys.bill.scene.writer.id, KEYS[kind])


def _sealed(keys: Keys) -> None:
    """The creator is a member who has not consented: no device opens their records (`credentials.eligibility`)."""
    keys.execute("UPDATE hub.org_member SET consented = false WHERE principal_id = %s", keys.bill.scene.writer.id)


@both
@pytest.mark.parametrize("access", ["subscription", "api_key"])
@pytest.mark.parametrize("crossing", [False, True])
def test_an_own_access_no_device_opens_keeps_its_crossing_rule(
    keys: Keys, kind: str, access: str, crossing: bool
) -> None:
    """It serves nothing, but without the crossing nothing of the organization takes its place (`access.walk`)."""
    _settings(keys, own_to_dfx=crossing)
    _shared(keys, OTHER[kind], 90)
    _holds(keys, kind, access)
    assert _decided(keys) == (PROGRAM[kind], access)
    _sealed(keys)
    assert _decided(keys) == ((PROGRAM[OTHER[kind]], "subscription") if crossing else (PROGRAM[kind], access))


@both
@pytest.mark.parametrize("access", ["subscription", "api_key"])
def test_an_own_access_no_device_opens_names_the_program_while_nothing_else_serves(
    keys: Keys, kind: str, access: str
) -> None:
    """Also with the crossing: the task never keeps a program and kind the creator holds nothing for."""
    _settings(keys, own_to_dfx=True)
    _holds(keys, kind, access)
    _sealed(keys)
    assert _decided(keys) == (PROGRAM[kind], access)


@both
@pytest.mark.parametrize("access", ["subscription", "api_key"])
@pytest.mark.parametrize("crossing", [False, True])
@pytest.mark.parametrize("opened", [False, True])
def test_an_own_access_never_leads_to_paid_dfx_access_without_the_crossing(
    keys: Keys, kind: str, access: str, crossing: bool, opened: bool
) -> None:
    """The organization holds a live DFX key and no subscription serves: only an owner who allows the crossing and
    whose own access no device opens takes DFX access."""
    _dfx(keys)
    _features(keys, keys.device, *RUNS)
    _settings(keys, own_to_dfx=crossing)
    assert _decided(keys) == (PROGRAM[FIRST], "platform")  # nothing of their own
    _holds(keys, kind, access)
    if not opened:
        _sealed(keys)
    crosses = crossing and not opened
    assert _decided(keys) == ((PROGRAM[FIRST], "platform") if crosses else (PROGRAM[kind], access))


@both
@pytest.mark.parametrize("crossing", [False, True])
def test_a_task_of_the_first_program_alone_keeps_the_crossing_rule_of_both(
    keys: Keys, kind: str, crossing: bool
) -> None:
    _dfx(keys)
    _settings(keys, own_to_dfx=crossing)
    _own(keys, kind, 0)
    config, scene = keys.hub.config, keys.bill.scene
    wg, writer = UUID(scene.wg), UUID(scene.writer.id)
    with keys.hub.pool.connection() as connection:
        alone = frozenset({combinations.CLAUDE_CODE})
        found = defaults.within(connection, wg, writer, config.platform_root_key, alone)[0]
    expected = "platform" if crossing and kind == SECOND else "subscription"
    assert (found.program, found.kind) == (PROGRAM[FIRST], expected)


def test_a_task_of_the_first_program_without_an_access_of_it_names_what_is_missing(keys: Keys) -> None:
    """The owner holds an access of the second program alone and does not allow the crossing: the pin of the first
    program has no record, and the session says so (`unavailable.credential` in the web)."""
    _own(keys, SECOND, 0)
    task, session = _new(keys, model_id=MODEL[FIRST])
    assert _pin(keys, task) == (PROGRAM[FIRST], "subscription", False)
    missing = {"trigger": "start", "reason": "combination_unavailable", "detail": "credential"}
    assert _order(keys, session) == (None, None, None, missing)


@both
def test_an_own_access_a_device_opens_comes_before_one_none_opens(keys: Keys, kind: str) -> None:
    """No device runs the program of the own subscription: the own key of the other program serves, no crossing."""
    _holds(keys, SECOND, "subscription" if kind == SECOND else "api_key")
    _holds(keys, FIRST, "api_key" if kind == SECOND else "subscription")
    _features(keys, keys.device, *(name for name in RUNS if name != CODEX_RUNTIME))
    assert _decided(keys) == (PROGRAM[FIRST], "api_key" if kind == SECOND else "subscription")


@both
@pytest.mark.parametrize("why", ["login", "blocked"])
def test_a_dead_own_subscription_bars_nothing_also_where_no_device_opens_it(keys: Keys, kind: str, why: str) -> None:
    """A record its provider refused or that needs a login is no access on whatever device, which is asked before the
    device is (`access.own_step`, ADR-818): without the crossing the task leaves its program for one that serves."""
    own = _own(keys, kind, 0)
    _shared(keys, OTHER[kind], 50)
    _sealed(keys)
    assert _decided(keys) == (PROGRAM[kind], "subscription")  # alive: it bars, opened or not
    if why == "login":
        _needs_login(keys, own)
    else:
        _mark(keys, _limit_key(keys, kind, own, "own"), limits.BLOCKED, until=None)
    assert _decided(keys) == (PROGRAM[OTHER[kind]], "subscription")


@both
def test_an_own_subscription_that_cannot_serve_names_its_program_while_nothing_else_does(keys: Keys, kind: str) -> None:
    _needs_login(keys, _own(keys, kind, 0))
    assert _decided(keys) == (PROGRAM[kind], "subscription")


@both
@pytest.mark.parametrize("access", ["subscription", "api_key"])
@pytest.mark.parametrize("crossing", [False, True])
def test_without_any_device_the_own_accesses_of_both_programs_count(
    keys: Keys, kind: str, access: str, crossing: bool
) -> None:
    _dfx(keys)
    _settings(keys, own_to_dfx=crossing)
    _holds(keys, kind, access)
    _without_devices(keys)
    assert _decided(keys) == (PROGRAM[kind], access)


@both
@pytest.mark.parametrize("why", ["limit", "reading", "login", "deferred", "figure"])
def test_without_any_device_the_own_subscriptions_are_judged_by_their_limits_and_readings(
    keys: Keys, kind: str, why: str
) -> None:
    """Nobody can say what a device would open, but the hub knows which one is used up or needs a login: the free one
    names the program, which the task keeps."""
    out = _own(keys, kind, {"reading": 100, "figure": 95}.get(why, 0))
    key = _limit_key(keys, kind, out, "own")
    if why == "limit":
        _mark(keys, key)
    elif why == "login":
        _needs_login(keys, out)
    elif why == "deferred":
        _mark(keys, key, limits.DEFERRED)
    _own(keys, OTHER[kind], 90)
    _without_devices(keys)
    assert _decided(keys) == (PROGRAM[OTHER[kind]], "subscription")


@both
def test_without_any_device_the_own_subscription_released_first_decides(keys: Keys, kind: str) -> None:
    for found, hours in ((kind, 1), (OTHER[kind], 3)):
        _mark(keys, _limit_key(keys, found, _own(keys, found, 0), "own"), until=timedelta(hours=hours))
    _without_devices(keys)
    assert _decided(keys) == (PROGRAM[kind], "subscription")


@pytest.mark.parametrize("preference", ["platform", "api_key", "auto"])
def test_dfx_access_and_a_missing_key_run_the_first_program(keys: Keys, preference: str) -> None:
    _dfx(keys)
    _features(keys, keys.device, *RUNS)
    _settings(keys, preference)
    if preference != "auto":
        _shared(keys, SECOND, 0)
    task, _session = _new(keys)
    kind = "platform" if preference == "auto" else preference
    assert _pin(keys, task) == (PROGRAM[FIRST], kind, True)


@pytest.mark.parametrize("missing", [(CODEX_RUNTIME,), (PROGRAM_RECORDS,), (CODEX_RUNTIME, PROGRAM_RECORDS)])
def test_a_program_no_device_can_run_never_wins(keys: Keys, missing: tuple[str, ...]) -> None:
    _shared(keys, SECOND, 0)
    _shared(keys, FIRST, 90)
    _features(keys, keys.device, *(name for name in RUNS if name not in missing))
    task, _session = _new(keys)
    assert _pin(keys, task) == (PROGRAM[FIRST], "subscription", True)
    # a primary login needs no device that opens further ones, only the runtime
    primary = _org_record(keys)
    _reading(keys, primary, _desk(keys).org, 0)
    task, _session = _new(keys)
    expected = FIRST if CODEX_RUNTIME in missing else SECOND
    assert _pin(keys, task) == (PROGRAM[expected], "subscription", True)
    # the runtime of an offline device counts only while no device of the workgroup is online
    _features(keys, keys.issuer, *RUNS)
    task, _session = _new(keys)
    assert _pin(keys, task) == (PROGRAM[expected], "subscription", True)
    _desk(keys).offline(keys.device)
    task, _session = _new(keys)
    assert _pin(keys, task) == (PROGRAM[SECOND], "subscription", True)


@both
@pytest.mark.parametrize("terminal", [False, True])
def test_a_window_takes_part_in_the_choice_where_a_device_has_the_programs_terminal(
    keys: Keys, kind: str, terminal: bool
) -> None:
    """The freer subscription decides the program of a window as of every task; the second program counts for it only
    while a device announced `program.sessions`."""
    _shared(keys, kind, 10)
    _shared(keys, OTHER[kind], 60)
    _features(keys, keys.device, *RUNS, *((PROGRAM_SESSIONS,) if terminal else ()))
    keys.hub.clock.advance(1)  # after the readings, as `_new`
    response = _window(keys)
    assert response.status_code == 200, response.text
    expected = kind if terminal else FIRST
    assert _pin(keys, response.json()["task"]["task_id"]) == (PROGRAM[expected], "subscription", True)
    # an ordinary task needs no terminal
    task, _session = _new(keys)
    assert _pin(keys, task) == (PROGRAM[kind], "subscription", True)


@both
def test_a_device_whose_runner_refused_every_try_does_not_open_the_subscription(keys: Keys, kind: str) -> None:
    _refused(keys, _shared(keys, kind, 0), keys.device)
    _shared(keys, OTHER[kind], 90)
    task, _session = _new(keys)
    assert _pin(keys, task) == (PROGRAM[OTHER[kind]], "subscription", True)


@both
@pytest.mark.parametrize("held", ["shared", "own", "key", "none"])
def test_a_named_model_decides_the_program(keys: Keys, kind: str, held: str) -> None:
    """The family of the request's model decides, also against a better subscription of the other program; the task is
    then no choice of the hub, and the access kind follows what the creator holds for that program."""
    _shared(keys, OTHER[kind], 0)
    if held == "shared":
        _shared(keys, kind, 90)
    elif held == "own":
        _own(keys, kind, 90)
    elif held == "key":
        _record(keys, keys.bill.scene.writer.id, KEYS[kind])
    task, _session = _new(keys, model_id=MODEL[kind])
    assert _pin(keys, task) == (PROGRAM[kind], "api_key" if held == "key" else "subscription", False)


def test_the_programs_a_model_leaves_and_its_access_kind(keys: Keys) -> None:
    window_only = frozenset({combinations.CLAUDE_CODE})
    assert choice.programs_for(None, None) == combinations.FULL_PROGRAMS
    assert choice.programs_for(None, window_only) == window_only
    assert choice.programs_for(MODEL[SECOND], None) == {CODEX}
    assert choice.programs_for(MODEL[FIRST], None) == window_only
    # a task that may not run the second program: the check of the model refuses it (`pinning.for_new_task`)
    assert choice.programs_for(MODEL[SECOND], window_only) == window_only
    scene = keys.bill.scene
    asked = choice.Asked(UUID(scene.writer.id), UUID(keys.org), UUID(scene.wg), keys.hub.config.platform_root_key, T0)
    with keys.hub.pool.connection() as connection:
        for preference, expected in (("platform", "subscription"), ("api_key", "api_key")):
            found = choice.decide(connection, dataclasses.replace(asked, kind=preference), frozenset({CODEX}))
            assert (found.program, found.kind, found.by_hub) == (CODEX, expected, False)


def test_a_combination_a_person_or_an_admin_named_is_no_choice_of_the_hub(keys: Keys) -> None:
    for kind in KINDS:
        _shared(keys, kind, 10)
    named = {"agent_program": "claude-code", "provider_family": "claude", "access_kind": "subscription"}
    task, _session = _new(keys, **named)
    assert _pin(keys, task) == (PROGRAM[FIRST], "subscription", False)
    assert _put(keys, CODEX_LOGIN).status_code == 200
    task, _session = _new(keys)
    assert _pin(keys, task) == (CODEX, "subscription", False)
    with keys.hub.pool.connection() as connection:
        wg, writer = UUID(keys.bill.scene.wg), UUID(keys.bill.scene.writer.id)
        # a task that runs the first program alone: nothing was there to choose
        root, alone = keys.hub.config.platform_root_key, frozenset({combinations.CLAUDE_CODE})
        found = defaults.within(connection, wg, writer, root, alone)[0]
    assert (found.program, found.by_hub) == (PROGRAM[FIRST], False)


@both
@pytest.mark.parametrize(("used", "wins"), [(10, True), (95, False)])
def test_the_operators_pool_takes_part_by_its_figure_once_the_log_grants_it(
    keys: Keys, kind: str, used: float, wins: bool
) -> None:
    """A subscription of either program released for the operator's pool is one of the organization while the platform
    log grants it, on a platform device."""
    keys.execute("UPDATE hub.org SET platform_access = true WHERE id = %s", keys.org)
    _features(keys, keys.device, *RUNS, PROGRAM_PERSONAL)
    _kind(keys, keys.device, "platform")
    _shared(keys, OTHER[kind], 60)
    reader = keys.bill.scene.reader.id
    _further(keys, reader, used, fetched=keys.hub.clock(), orgs=[], pool=True, kind=kind)
    assert _decided(keys) == (PROGRAM[OTHER[kind]], "subscription")
    _grant_operator_subscriptions(keys, reader)
    assert _decided(keys) == (PROGRAM[kind if wins else OTHER[kind]], "subscription")


@both
def test_a_session_whose_only_access_is_the_operators_pool_gets_it_on_a_platform_device(keys: Keys, kind: str) -> None:
    """For either program: the task takes its program and the decision orders the session on the pooled record. Red
    before for the second one: no reader of the hub asked for its pooled record, so the session had no access."""
    keys.execute("UPDATE hub.org SET platform_access = true WHERE id = %s", keys.org)
    _features(keys, keys.device, *RUNS, PROGRAM_PERSONAL)
    _kind(keys, keys.device, "platform")
    reader = keys.bill.scene.reader.id
    pooled = _further(keys, reader, 10, fetched=keys.hub.clock(), orgs=[], pool=True, kind=kind)
    _grant_operator_subscriptions(keys, reader)
    task, session = _new(keys)
    assert _pin(keys, task) == (PROGRAM[kind], "subscription", True)
    assert _order(keys, session)[:3] == ("subscription", SHARED, pooled)


@both
def test_the_operators_pool_is_granted_used_and_revoked(keys: Keys, kind: str) -> None:
    """Review 1 of #3401: the whole way of the pool for either program. While the log grants it, a session of the
    organization runs on the pooled record; from the revocation on the next one gets what the organization holds."""
    keys.execute("UPDATE hub.org SET platform_access = true WHERE id = %s", keys.org)
    _features(keys, keys.device, *RUNS, PROGRAM_PERSONAL)
    _kind(keys, keys.device, "platform")
    reader = keys.bill.scene.reader.id
    pooled = _further(keys, reader, 10, fetched=keys.hub.clock(), orgs=[], pool=True, kind=kind)
    held = _shared(keys, OTHER[kind], 60)
    log = _grant_operator_subscriptions(keys, reader)
    task, session = _new(keys)
    assert _pin(keys, task) == (PROGRAM[kind], "subscription", True)
    assert _order(keys, session)[:3] == ("subscription", SHARED, pooled)
    log.add("org_operator_subscriptions", org=keys.org, granted=False)
    insert_platform_entries(keys.hub.pool, log.entries[-1:], keys.hub.clock(), first=len(log.entries) - 1)
    task, session = _new(keys)
    assert _pin(keys, task) == (PROGRAM[OTHER[kind]], "subscription", True)
    assert _order(keys, session)[:3] == ("subscription", SHARED, held)


@both
def test_the_operators_pool_takes_no_part_without_a_platform_device(keys: Keys, kind: str) -> None:
    """The walk reads the pool on a platform device alone, for either program, so without one an unused pooled record
    neither beats a nearly used-up one of the other program nor decides the access kind: DFX access stays."""
    _dfx(keys)
    _kind(keys, keys.issuer, "org")  # the DFX key made it a platform device
    keys.execute("UPDATE hub.org SET platform_access = true WHERE id = %s", keys.org)
    _features(keys, keys.device, *RUNS, PROGRAM_PERSONAL)
    reader = keys.bill.scene.reader.id
    pooled = _further(keys, reader, 0, fetched=keys.hub.clock(), orgs=[], pool=True, kind=kind)
    _grant_operator_subscriptions(keys, reader)
    assert _decided(keys) == (PROGRAM[FIRST], "platform")
    _mark(keys, pooled)  # nor while it waits for its release
    assert _decided(keys) == (PROGRAM[FIRST], "platform")
    _lifted(keys, pooled)
    held = _shared(keys, OTHER[kind], 90)
    task, session = _new(keys)
    assert _pin(keys, task) == (PROGRAM[OTHER[kind]], "subscription", True)
    assert _order(keys, session)[:3] == ("subscription", SHARED, held)
    _kind(keys, keys.device, "platform")
    assert _decided(keys) == (PROGRAM[kind], "subscription")


WHERE = pytest.mark.parametrize("there", [True, False], ids=["with-the-platform-state", "without-it"])
"""A record that verifies only as a platform device judges it, or only as every other device does."""


@both
@WHERE
@pytest.mark.parametrize("given", [_shared, _released], ids=["organization", "member"])
def test_a_subscription_takes_part_only_on_a_device_whose_verdict_verifies_it(
    keys: Keys, monkeypatch: pytest.MonkeyPatch, kind: str, given: Any, there: bool
) -> None:
    """The walk judges with the verified platform state on a platform device and without it on every other one, and so
    does the choice, for either program. Red before: the choice judged with the platform state alone, so a subscription
    that serves on the other devices was dropped, and one that serves on platform devices counted for the others."""
    keys.execute("UPDATE hub.org SET platform_access = true WHERE id = %s", keys.org)
    _features(keys, keys.device, *RUNS, PROGRAM_PERSONAL)
    _grant_operator_subscriptions(keys)
    best = given(keys, kind, 10)
    _shared(keys, OTHER[kind], 60)
    verified_only(monkeypatch, best, there=there)
    for on_platform in (True, False):
        _kind(keys, keys.device, "platform" if on_platform else "org")
        assert _decided(keys) == (PROGRAM[kind if on_platform is there else OTHER[kind]], "subscription")


@both
@WHERE
@pytest.mark.parametrize("given", [_shared, _released], ids=["organization", "member"])
def test_the_next_attempt_of_a_subagent_goes_to_the_device_whose_verdict_verifies_its_subscription(
    keys: Keys, monkeypatch: pytest.MonkeyPatch, kind: str, given: Any, there: bool
) -> None:
    """Of a platform device and another one that both open the only subscription of the subagent's program."""
    keys.execute("UPDATE hub.org SET platform_access = true WHERE id = %s", keys.org)
    for device, on in ((keys.device, "platform"), (keys.issuer, "org")):
        _features(keys, device, *RUNS, PROGRAM_PERSONAL)
        _kind(keys, device, on)
    _grant_operator_subscriptions(keys)
    record = given(keys, kind, 10)
    scene, root, now = keys.bill.scene, keys.hub.config.platform_root_key, keys.hub.clock()
    asked = choice.Asked(UUID(scene.writer.id), UUID(keys.org), UUID(scene.wg), root, now, kind="subscription")
    among = (keys.device.id, keys.issuer.id)
    with keys.hub.pool.connection() as connection:
        assert choice.again(connection, asked, PROGRAM[kind], among) == frozenset(among)
        verified_only(monkeypatch, record, there=there)
        found = choice.again(connection, asked, PROGRAM[kind], among)
    assert found == {keys.device.id if there else keys.issuer.id}


@both
@WHERE
def test_the_access_kind_counts_a_subscription_only_with_a_device_whose_verdict_verifies_it(
    keys: Keys, monkeypatch: pytest.MonkeyPatch, kind: str, there: bool
) -> None:
    """DFX access stays while the workgroup has only devices that could not run a session on the subscription."""
    _dfx(keys)
    keys.execute("UPDATE hub.org SET platform_access = true WHERE id = %s", keys.org)
    _features(keys, keys.device, *RUNS)
    _grant_operator_subscriptions(keys)
    verified_only(monkeypatch, _shared(keys, kind, 10), there=there)
    for on_platform in (True, False):
        for device in (keys.device, keys.issuer):
            _kind(keys, device, "platform" if on_platform else "org")
        serves = on_platform is there
        assert _decided(keys) == ((PROGRAM[kind], "subscription") if serves else (PROGRAM[FIRST], "platform"))


@both
def test_a_subscription_counts_only_on_the_devices_an_organization_that_has_it_serves(kind: str) -> None:
    """Released by name for the task's organization it serves on every device, through the operator's pool on a platform
    device alone, and for another organization of an admin only on a device that admits that one; what one release
    gives on one device is no reason for another device."""
    mine, theirs, owner, record = new_id(), new_id(), new_id(), new_id()
    plain, admits, platform = (
        choice.Device(new_id(), frozenset({PROGRAM[kind]}), frozenset(), True, on) for on in (False, False, True)
    )
    devices = [plain, admits, platform]
    seen = choice.Seen(devices, {device.id: {owner} for device in devices}, mine, {admits.id: (theirs,)})

    def on(named: str | None = None, pooled: str | None = None, *, own: bool = False) -> set[UUID]:
        by_name, by_pool = (frozenset(org for org in [one] if org is not None) for one in (named, pooled))
        item = choice.Access(PROGRAM[kind], record, UUID(owner), UUID(record), None, own=own)
        return seen.on(dataclasses.replace(item, named=by_name, pooled=by_pool))

    every = {UUID(device.id) for device in devices}
    assert on(own=True) == on(named=mine) == every
    assert on(pooled=mine) == {UUID(platform.id)}
    assert on(named=theirs) == {UUID(admits.id)}
    assert on(named=theirs, pooled=mine) == {UUID(admits.id), UUID(platform.id)}
    assert on(pooled=theirs) == set()


@both
@pytest.mark.parametrize("opens", [False, True])
def test_an_own_login_yields_to_the_organizations_further_one_only_where_a_device_opens_it(
    keys: Keys, kind: str, opens: bool
) -> None:
    """The own login of an account the organization holds as a further record stays where no device opens that one
    (`opening.yields_on`), else the task had no access; every device opens one of the first program."""
    _features(keys, keys.device, *(name for name in RUNS if opens or name != PROGRAM_RECORDS))
    own, held = _own(keys, kind, 0), org_further(keys, keys.bill.scene.admin, 0, kind)
    _account(keys, own, held)
    task, session = _new(keys)
    assert _pin(keys, task) == (PROGRAM[kind], "subscription", True)
    serves = opens or kind == FIRST
    assert _order(keys, session)[:3] == ("subscription", *((SHARED, held) if serves else ("own", None)))


@both
def test_an_own_login_stays_while_no_device_opens_the_credentials_of_the_releasing_member(
    keys: Keys, kind: str
) -> None:
    """Review 2 of #3707: another member released a record of the same account and the device announced the feature, but
    no device holds that member's key, so the own login still decides the program and serves the session."""
    _features(keys, keys.device, *RUNS, PROGRAM_PERSONAL)
    own, held = _own(keys, kind, 0), _released(keys, kind, 0)
    _account(keys, own, held)
    reader = keys.bill.scene.reader.id
    keys.execute("UPDATE hub.org_member SET consented = false WHERE principal_id = %s", reader)
    task, session = _new(keys)
    assert _pin(keys, task) == (PROGRAM[kind], "subscription", True)
    assert _order(keys, session)[:3] == ("subscription", "own", None)


@both
def test_a_used_up_own_login_leaves_the_organizations_to_the_devices_where_it_gives_way(keys: Keys, kind: str) -> None:
    """The own login is used up and, without the crossing, keeps the organization's away. On the one device that opens
    the organization's subscription of the same account it gives way, so that one serves there now instead of the wait
    for the own one; of another account it bars it on every device."""
    keys.execute("DELETE FROM hub.key_wrap WHERE scope = 'cred' AND recipient_id = %s", keys.issuer.id)
    _features(keys, keys.issuer, *RUNS)
    _desk(keys).online(keys.issuer, ROOM)
    writer = keys.bill.scene.writer.id
    own, held = _own(keys, kind, 0), org_further(keys, keys.bill.scene.admin, 0, kind)
    mine = limits.own_key(writer, None if kind == FIRST else FAMILY[kind])
    _mark(keys, mine)

    def chosen() -> tuple[str, str | None]:
        scene, config = keys.bill.scene, keys.hub.config
        asked = choice.Asked(UUID(writer), UUID(keys.org), UUID(scene.wg), config.platform_root_key, keys.hub.clock())
        with keys.hub.pool.connection() as connection:
            found = choice.decide(connection, asked, combinations.FULL_PROGRAMS)
        return found.program, found.access

    if kind == SECOND:  # a task of the first program alone compares nothing (`choice._chosen`)
        assert chosen() == (PROGRAM[kind], mine)
    _account(keys, own, held)
    better = _shared(keys, SECOND, 90) if kind == FIRST else None  # so both programs are compared
    assert better != held
    assert chosen() == (PROGRAM[kind], held)


def test_a_token_file_of_a_device_takes_no_part(keys: Keys) -> None:
    """A leftover snapshot of a platform device is read by nothing, also with the grant (ADR-538)."""
    _shared(keys, SECOND, 60)
    _kind(keys, keys.device, "platform")
    _grant_operator_subscriptions(keys, keys.bill.scene.reader.id)
    _files(keys, keys.device, _file("max-01", 10))
    assert _decided(keys) == (CODEX, "subscription")


# --- a task created while nobody had an access ---


def _combination(kind: str) -> dict[str, str]:
    """The combination a request names for the subscription of `kind`."""
    return {"agent_program": PROGRAM[kind], "provider_family": FAMILY[kind], "access_kind": "subscription"}


def _fails(keys: Keys, session: str) -> None:
    """The main session's start finds no model access."""
    _desk(keys).walk(session, "vm_assigning")
    keys.hub.clock.advance(1)
    _desk(keys).transition(session, "failed", combinations.UNAVAILABLE)


def _without_access(keys: Keys, **request: Any) -> tuple[str, str]:
    """A new task of the writer, who like the organization holds no access, and its failed main session."""
    task, session = _new(keys, **request)
    assert _order(keys, session)[3] == {
        "trigger": "start",
        "reason": combinations.UNAVAILABLE,
        "detail": combinations.CREDENTIAL,
    }
    _fails(keys, session)
    return task, session


def _connected(keys: Keys, kind: str, access: str = "subscription") -> int:
    """The writer stores a login or an API key of the program of `kind`, as `PUT /v1/me/credentials/{kind}` does: the
    attempts the request itself created; the worker's are created and placed when it returns."""
    writer = keys.bill.scene.writer.id
    now, stored = keys.hub.clock.advance(1), kind if access == "subscription" else KEYS[kind]
    _holds(keys, kind, access)
    keys.execute("UPDATE hub.credential SET updated_at = %s WHERE owner_id = %s AND kind = %s", now, writer, stored)
    effects = Effects()
    with keys.hub.pool.connection() as connection, connection.transaction():
        created = model_retry.after_credential(connection, UUID(writer), stored, now, effects)
    scheduler_signals.bind(_desk(keys).hub.app.state.hub)
    effects.flush()
    scheduler_signals.wait()
    return created


def _mains(keys: Keys, task: str) -> list[str]:
    """The task's main sessions, oldest first."""
    found = "SELECT id::text FROM hub.session WHERE task_id = %s AND depth = 0 ORDER BY created_at, id"
    return [str(session) for (session,) in keys.rows(found, task)]


@both
@pytest.mark.parametrize("access", ["subscription", "api_key"])
def test_a_login_of_either_program_continues_a_task_created_without_any_access(
    keys: Keys, kind: str, access: str
) -> None:
    """Nothing was there to choose from, so the task got the first program. Red before: only a login of that program
    continued it. Now one of either does, and its next attempt runs the program there is an access for; the choice is
    the worker's, never the request's."""
    task, first = _without_access(keys)
    assert _pin(keys, task) == (PROGRAM[FIRST], "subscription", True)
    assert _connected(keys, kind, access) == 0
    [failed, second] = _mains(keys, task)
    assert failed == first
    assert _pin(keys, task) == (PROGRAM[kind], access, True)
    assert _order(keys, second)[:2] == (access, "own")
    assert keys.rows("SELECT count(*) FROM hub.model_retry_due WHERE done_at IS NULL") == [(0,)]


@both
def test_the_model_of_the_role_is_chosen_again_with_the_program(keys: Keys, kind: str) -> None:
    """The organization's role model runs only in the program of its family: the first attempt of the second program's
    had none, the next one has it."""
    _role_model(keys, MODEL[kind])
    stored = "SELECT model_id, model_by_role FROM hub.task WHERE id = %s"
    task, _session = _without_access(keys)
    assert keys.rows(stored, task) == [(MODEL[FIRST], True) if kind == FIRST else (None, False)]
    _connected(keys, kind)
    assert keys.rows(stored, task) == [(MODEL[kind], True)]


@both
@pytest.mark.parametrize("named", ["combination", "model"])
def test_a_program_a_person_named_waits_for_its_own_login(keys: Keys, kind: str, named: str) -> None:
    """Named itself or by its model: it stays exactly as named, and only a login of that program continues the task."""
    request = _combination(kind) if named == "combination" else {"model_id": MODEL[kind]}
    task, first = _without_access(keys, **request)
    _connected(keys, OTHER[kind])
    assert _mains(keys, task) == [first]
    assert _pin(keys, task) == (PROGRAM[kind], "subscription", False)
    assert _connected(keys, kind) == 1
    assert len(_mains(keys, task)) == 2
    assert _pin(keys, task) == (PROGRAM[kind], "subscription", False)


def _hub_gave(keys: Keys, task: str, kind: str) -> None:
    """The program the hub chose for the task is the one of `kind`. A new task gets the first one while nobody has an
    access, and the second one while its owner has a login of it that is gone when the session starts."""
    if kind == SECOND:
        access_cases.unpinned(_desk(keys), task)
        with keys.hub.pool.connection() as connection:
            pinning.store(connection, UUID(task), dataclasses.replace(pinning.SECOND, by_hub=True), keys.hub.clock())
    assert _pin(keys, task) == (PROGRAM[kind], "subscription", True)


@both
def test_a_model_a_person_chose_since_keeps_the_program_the_hub_gave(keys: Keys, kind: str) -> None:
    """The model runs only in that program, so the choice is no longer the hub's."""
    task, first = _without_access(keys)
    _hub_gave(keys, task, kind)
    writer = keys.bill.scene.writer.browser
    response = writer.put(f"/v1/tasks/{task}/model", json={"model_id": MODEL[kind]})
    assert response.status_code == 200, response.text
    _connected(keys, OTHER[kind])
    assert _mains(keys, task) == [first]
    _connected(keys, kind)
    assert len(_mains(keys, task)) == 2
    assert _pin(keys, task) == (PROGRAM[kind], "subscription", True)
    assert keys.rows("SELECT model_id FROM hub.task WHERE id = %s", task) == [(MODEL[kind],)]


@both
def test_a_task_that_worked_keeps_its_program(keys: Keys, kind: str) -> None:
    """It has a conversation of that program: a later failure for want of an access is answered by its login alone."""
    task, session = _new(keys)
    _hub_gave(keys, task, kind)
    _working(keys, session)
    _desk(keys).transition(session, "failed", combinations.UNAVAILABLE)
    with keys.hub.pool.connection() as connection:
        facts = model_kinds.facts_of(connection, UUID(session), combinations.UNAVAILABLE)
    assert (facts["open"], model_kinds.serving(facts)) == (False, frozenset({kind}))
    _connected(keys, OTHER[kind])
    assert _mains(keys, task) == [session]
    assert _pin(keys, task) == (PROGRAM[kind], "subscription", True)


@both
@pytest.mark.parametrize("closed", [False, True])
def test_the_next_prompt_of_a_task_without_an_access_chooses_its_program_again(
    keys: Keys, kind: str, closed: bool
) -> None:
    """A person's follow-up creates the next attempt itself, also when it opens a task closed since. Red before for a
    closed one: its own reason no longer names the missing access."""
    task, first = _without_access(keys)
    if closed:
        keys.execute("UPDATE hub.task SET state = 'closed', state_reason = NULL, closed_at = now() WHERE id = %s", task)
    keys.hub.clock.advance(1)
    _own(keys, kind, 10)
    response = _desk(keys).prompt(keys.bill.scene.writer, task)
    assert response.status_code == 200, response.text
    second = response.json()["session_id"]
    assert _mains(keys, task) == [first, second]
    assert _pin(keys, task) == (PROGRAM[kind], "subscription", True)
    assert _order(keys, second)[:2] == ("subscription", "own")


@both
def test_the_platforms_own_attempt_chooses_the_program_again(keys: Keys, kind: str) -> None:
    """The session found no access although its owner holds one, of either program (HOT-51,
    `agent_hub.sessions.recovery`): the login is older than the session, so no write continues the task."""
    task, first = _new(keys)
    before = keys.hub.clock() - timedelta(hours=1)
    keys.execute("UPDATE hub.credential SET updated_at = %s WHERE id = %s", before, _own(keys, kind, 10))
    _fails(keys, first)
    causes = "SELECT recovery_cause FROM hub.session WHERE task_id = %s ORDER BY created_at, id"
    assert keys.rows(causes, task) == [(None,), (combinations.UNAVAILABLE,)]
    assert _pin(keys, task) == (PROGRAM[kind], "subscription", True)


@both
def test_an_access_only_the_device_refused_keeps_the_program_of_the_platforms_own_attempt(
    keys: Keys, kind: str
) -> None:
    """The start failed because of its device (`health.device_access`): the attempt tries the same program on another
    one, although a subscription of the other program is free, for either program."""
    held = _shared(keys, kind, 10)
    task, first = _new(keys)
    assert _order(keys, first)[:3] == ("subscription", SHARED, held)
    _refuse(keys, first, keys.device.id, "unreadable")
    _decided_again(keys, first)
    assert _order(keys, first)[0] is None
    _shared(keys, OTHER[kind], 0)
    _fails(keys, first)
    with keys.hub.pool.connection() as connection:
        assert health.device_access(connection, first)
    causes = "SELECT recovery_cause FROM hub.session WHERE task_id = %s ORDER BY created_at, id"
    assert keys.rows(causes, task) == [(None,), (combinations.UNAVAILABLE,)]
    assert _pin(keys, task) == (PROGRAM[kind], "subscription", True)


Start = Callable[[Any, TaskRow, datetime, Effects], object]
"""A start of the hub's own, with the locked task, the time and the effects of its transaction."""


def _started(keys: Keys, task: str, start: Start) -> str:
    """The main session `start` gives the task, once the scheduler's worker did its work after it."""
    now, effects = keys.hub.clock.advance(1), Effects()
    before = _mains(keys, task)
    with keys.hub.pool.connection() as connection, connection.transaction():
        row = lock_task(connection, UUID(task))
        assert row is not None
        start(connection, row, now, effects)
    scheduler_signals.bind(_desk(keys).hub.app.state.hub)
    effects.flush()
    scheduler_signals.wait()
    [*earlier, session] = _mains(keys, task)
    assert earlier == before
    return session


def _reports(connection: Any, task: TaskRow, now: datetime, effects: Effects) -> None:
    """A device's report on a pull request of the task (`contexts.watch._wake`)."""
    assert watch._start(connection, task, now=now, online_seconds=60, effects=effects, later=True) == "started"


def _fixes(connection: Any, task: TaskRow, now: datetime, effects: Effects) -> None:
    """The sweep of auto-fix (`autofix.wake`): its placement is decided before the choice."""
    decided = watch.placement(connection, task, now, 60)
    assert isinstance(decided, Placement)
    locked: list[bool] = []
    watch._start(
        connection,
        task,
        now=now,
        online_seconds=60,
        effects=effects,
        reason=prompts.CONFLICT_FIX_REASON,
        placed=lambda: locked.append(True),
        decided=decided,
    )
    assert locked == [True]


def _guards(connection: Any, task: TaskRow, now: datetime, effects: Effects) -> None:
    """The guard of open pull requests, and the coordinator's wake."""
    openpulls.start_main(connection, task, now, 60, effects)


def _monitors(connection: Any, task: TaskRow, now: datetime, effects: Effects) -> None:
    """The due run of a monitor."""
    assert monitor_placement.place(connection, task.id, now, online_seconds=60, effects=effects)


def _notices(connection: Any, task: TaskRow, now: datetime, effects: Effects) -> None:
    """The monitor sweep places a hosted orchestrator for a waiting notice (`monitorops.orchestrator.place`)."""
    owner = task.owner_id
    assert notice_placement.place(connection, owner, task.id, now, online_seconds=60, effects=effects) is not None


STARTS = pytest.mark.parametrize(
    "start", [_reports, _fixes, _guards, _monitors], ids=["report", "auto-fix", "guard", "monitor"]
)


def _other_program_failed(keys: Keys, kind: str, start: Start) -> str:
    """A task `start` may start again, which the hub gave the program of the other kind and which failed without an
    access; its owner has a login of `kind` since, whose write continued nothing."""
    task, first = _new(keys)
    _hub_gave(keys, task, OTHER[kind])
    if start is _monitors:
        ops = keys.bill.meter.ops
        assert ops.scene.writer.browser.put(f"/v1/tasks/{task}/modes/monitor", json={}).status_code == 200
        _checked(ops, task)
    _fails(keys, first)
    _own(keys, kind, 10)
    return task


@both
@STARTS
def test_every_start_of_the_hub_chooses_the_program_of_a_task_without_an_access_again(
    keys: Keys, kind: str, start: Start
) -> None:
    """The start is none that follows a login or the failure. Red before: the session started on the program the hub had
    chosen without any access, which has none, and failed again."""
    task = _other_program_failed(keys, kind, start)
    second = _started(keys, task, start)
    assert _pin(keys, task) == (PROGRAM[kind], "subscription", True)
    assert _runs(keys, second)[2] == keys.device.id
    assert _order(keys, second)[:2] == ("subscription", "own")


@both
@STARTS
def test_a_start_after_a_refusal_of_the_device_alone_keeps_the_program(
    keys: Keys, monkeypatch: pytest.MonkeyPatch, kind: str, start: Start
) -> None:
    """As the platform's own attempt: another device is tried for the same program first."""
    task = _other_program_failed(keys, kind, start)
    monkeypatch.setattr(health, "device_access", lambda _connection, _session: True)
    _started(keys, task, start)
    assert _pin(keys, task) == (PROGRAM[OTHER[kind]], "subscription", True)


# --- a hosted orchestrator created while nobody had an access ---


def _orchestrator(keys: Keys, chosen: str | None = None, **request: Any) -> tuple[str, str]:
    """A hosted orchestrator of the writer in their private organization, created while nobody had an access, and its
    main session, which did not fail yet: without a combination, as the hub leaves it with the first program, with the
    second one the hub gave it (`chosen`), or with the combination its request named."""
    task, session = _new(keys, **request)
    if not request:
        access_cases.unpinned(_desk(keys), task)
    if chosen == SECOND:
        with keys.hub.pool.connection() as connection:
            pinning.store(connection, UUID(task), dataclasses.replace(pinning.SECOND, by_hub=True), keys.hub.clock())
    private = _private_org(keys, keys.device)
    profile = json.dumps(BUILTIN[ORCHESTRATOR].as_json())
    keys.execute("UPDATE hub.session SET org_id = %s WHERE id = %s", private, session)
    keys.execute(
        "UPDATE hub.task SET org_id = %s, agent_profile = %s, model_id = NULL, model_by_role = false WHERE id = %s",
        private,
        profile,
        task,
    )
    _features(keys, keys.device, *RUNS, PROGRAM_SESSIONS, PROGRAM_PERSONAL)
    return task, session


def _finds_nothing(keys: Keys, session: str) -> None:
    """The main session's start finds no model access, with the reason of its task: pinned or not."""
    pinned = keys.rows(
        "SELECT 1 FROM hub.task_combination c JOIN hub.session s ON s.task_id = c.task_id WHERE s.id = %s", session
    )
    _desk(keys).walk(session, "vm_assigning")
    keys.hub.clock.advance(1)
    _desk(keys).transition(session, "failed", combinations.UNAVAILABLE if pinned else decision.UNAVAILABLE)


def _platform(keys: Keys, device: Any) -> None:
    """The device is a platform device, on which the operator's pool serves the organization with the writer's
    subscriptions."""
    keys.execute("UPDATE hub.org SET platform_access = true WHERE id = %s", keys.org)
    keys.bill.platform(device)
    _grant_operator_subscriptions(keys, keys.bill.scene.writer.id)


def _given(keys: Keys, kind: str, path: str) -> str:
    """A subscription of `kind` starts to serve the organization on `path` (`_stored`), and the worker did its work
    after it. Its record."""
    if path == "pool":
        _platform(keys, keys.device)
    record = _stored(keys, kind, path)
    _told(keys, kind, path, record)
    return record


def _stored(keys: Keys, kind: str, path: str, holder: Any = None) -> str:
    """The subscription of `_given`: the organization's primary or further record, whose key the scene's device holds or
    `holder`, a person's record released to it, or one of the operator's pool."""
    if path in {"primary", "further"}:
        return org_further(keys, keys.bill.scene.admin, 10, kind, primary=path == "primary", holder=holder)
    pool, writer = path == "pool", keys.bill.scene.writer.id
    return _further(keys, writer, 10, fetched=keys.hub.clock(), orgs=[] if pool else None, pool=pool, kind=kind)


def _told(keys: Keys, kind: str, path: str, record: str, *, ended: bool = False) -> None:
    """The login or the release of `record` was stored now, and the worker did its work after it; with `ended` its owner
    logged out of it before the worker did."""
    writer = keys.bill.scene.writer.id
    now, effects = keys.hub.clock.advance(1), Effects()
    keys.execute("UPDATE hub.credential SET updated_at = %s, ended_version = NULL WHERE id = %s", now, record)
    with keys.hub.pool.connection() as connection, connection.transaction():
        if path in {"primary", "further"}:
            model_retry.after_org_credential(connection, UUID(keys.org), kind, now, effects)
        else:
            model_retry.after_own_record(connection, UUID(writer), kind, now, effects)
    if ended:
        _logged_out(keys, record)
    scheduler_signals.bind(_desk(keys).hub.app.state.hub)
    effects.flush()
    scheduler_signals.wait()


def _combinations(keys: Keys, task: str) -> list[tuple[Any, ...]]:
    """As `_pin`; empty for a hosted orchestrator without a combination."""
    return keys.rows("SELECT agent_program, access_kind, by_hub FROM hub.task_combination WHERE task_id = %s", task)


@pytest.mark.parametrize(
    ("kind", "path"),
    [
        (SECOND, "primary"),  # an organization holds a primary record of the second program alone
        *((kind, path) for path in ("further", "released", "pool") for kind in KINDS),
    ],
)
def test_a_subscription_of_either_program_continues_a_hosted_orchestrator_without_a_program(
    keys: Keys, kind: str, path: str
) -> None:
    """Red before: without a combination only one of the first program did. The hub chooses its program before the
    attempt, and the first one leaves it without a combination."""
    task, first = _orchestrator(keys)
    _finds_nothing(keys, first)
    record = _given(keys, kind, path)
    [failed, second] = _mains(keys, task)
    assert failed == first
    assert _combinations(keys, task) == ([(CODEX, "subscription", True)] if kind == SECOND else [])
    assert _order(keys, second)[:3] == ("subscription", SHARED, record)


@both
@pytest.mark.parametrize("access", ["subscription", "api_key"])
def test_an_own_access_of_either_program_continues_a_hosted_orchestrator_no_organization_serves(
    keys: Keys, kind: str, access: str
) -> None:
    """It walks its owner's own accesses then, as every session."""
    task, first = _orchestrator(keys)
    _finds_nothing(keys, first)
    assert _connected(keys, kind, access) == 0
    [failed, second] = _mains(keys, task)
    assert failed == first
    assert _combinations(keys, task) == ([(CODEX, access, True)] if kind == SECOND else [])
    assert _order(keys, second)[:2] == (access, "own")


@both
def test_a_program_the_hub_gave_a_hosted_orchestrator_is_open_for_the_other_one(keys: Keys, kind: str) -> None:
    """It never worked, so a subscription of the other program continues it, whichever it has."""
    task, first = _orchestrator(keys, chosen=kind)
    _finds_nothing(keys, first)
    record = _given(keys, OTHER[kind], "further")
    [_failed, second] = _mains(keys, task)
    assert _combinations(keys, task) == [(PROGRAM[OTHER[kind]], "subscription", True)]
    assert _order(keys, second)[:3] == ("subscription", SHARED, record)


@both
def test_a_program_a_person_named_for_a_hosted_orchestrator_stays(keys: Keys, kind: str) -> None:
    task, first = _orchestrator(keys, **_combination(kind))
    _finds_nothing(keys, first)
    _given(keys, OTHER[kind], "further")
    assert _mains(keys, task) == [first]
    _given(keys, kind, "further")
    assert len(_mains(keys, task)) == 2
    assert _combinations(keys, task) == [(PROGRAM[kind], "subscription", False)]


@both
def test_a_hosted_orchestrator_that_worked_keeps_its_program(keys: Keys, kind: str) -> None:
    """Its conversation belongs to that program: a subscription of the other one starts nothing."""
    task, session = _orchestrator(keys, chosen=kind)
    before = _combinations(keys, task)
    reason = combinations.UNAVAILABLE if before else decision.UNAVAILABLE
    _desk(keys).transition(_working(keys, session), "failed", reason)
    with keys.hub.pool.connection() as connection:
        facts = model_kinds.facts_of(connection, UUID(session), reason)
    assert (facts["hosted"], facts["open"]) == (True, False)
    assert model_kinds.accepted(facts).intersection(KINDS) == {kind}
    _given(keys, OTHER[kind], "further")
    assert _mains(keys, task) == [session]
    assert _combinations(keys, task) == before


@both
def test_the_platforms_own_attempt_chooses_the_program_of_a_hosted_orchestrator_again(keys: Keys, kind: str) -> None:
    """The subscription is older than the session that did not find it (HOT-51), so no login continues the task."""
    task, first = _orchestrator(keys)
    record = org_further(keys, keys.bill.scene.admin, 10, kind)
    before = keys.hub.clock() - timedelta(hours=1)
    keys.execute("UPDATE hub.credential SET updated_at = %s WHERE id = %s", before, record)
    _finds_nothing(keys, first)
    causes = "SELECT recovery_cause FROM hub.session WHERE task_id = %s ORDER BY created_at, id"
    assert keys.rows(causes, task) == [(None,), (decision.UNAVAILABLE,)]
    assert _combinations(keys, task) == ([(CODEX, "subscription", True)] if kind == SECOND else [])


def _beside(keys: Keys, task: str) -> None:
    """The other device acts in the private organization as well, runs orchestrators of both programs and has room; the
    device the orchestrator starts on opens no record of the organization."""
    keys.execute("DELETE FROM hub.key_wrap WHERE scope = 'cred' AND recipient_id = %s", keys.device.id)
    keys.execute(
        "INSERT INTO hub.org_member (org_id, principal_id, kind, role, joined_seq)"
        " SELECT org_id, %s, 'device', 'device', 0 FROM hub.task WHERE id = %s",
        keys.issuer.id,
        task,
    )
    _features(keys, keys.issuer, *RUNS, PROGRAM_SESSIONS, PROGRAM_PERSONAL)
    _desk(keys).online(keys.issuer, ROOM)


PATHS = pytest.mark.parametrize("path", ["further", "released", "pool"])


def _only_there(keys: Keys, monkeypatch: pytest.MonkeyPatch, kind: str, path: str) -> str:
    """A subscription that serves the organization on the other device alone: only that one holds the key of the
    organization's record, only there the hub's verdict verifies the released one, and only that one is a platform
    device, which the operator's pool reaches. Its record."""
    if path != "further":
        _platform(keys, keys.issuer)
    record = _stored(keys, kind, path, keys.issuer)
    if path == "released":
        verified_only(monkeypatch, record, there=True)
    return record


@both
@PATHS
def test_a_login_continues_a_hosted_orchestrator_on_another_device_than_the_one_it_failed_on(
    keys: Keys, monkeypatch: pytest.MonkeyPatch, kind: str, path: str
) -> None:
    """Red before: what counts was judged on the failed session's device alone, so the login was used up and the
    orchestrator stayed failed."""
    task, first = _orchestrator(keys)
    _beside(keys, task)
    _finds_nothing(keys, first)
    record = _only_there(keys, monkeypatch, kind, path)
    _told(keys, kind, path, record)
    [failed, second] = _mains(keys, task)
    assert failed == first
    assert _combinations(keys, task) == ([(CODEX, "subscription", True)] if kind == SECOND else [])
    assert _runs(keys, second)[2] == keys.issuer.id
    assert _order(keys, second)[:3] == ("subscription", SHARED, record)


@both
@PATHS
def test_the_platforms_own_attempt_counts_a_subscription_another_device_opens(
    keys: Keys, monkeypatch: pytest.MonkeyPatch, kind: str, path: str
) -> None:
    """The subscription is older than the session, which its device could not give it (HOT-51)."""
    task, first = _orchestrator(keys)
    _beside(keys, task)
    before = keys.hub.clock() - timedelta(hours=1)
    record = _only_there(keys, monkeypatch, kind, path)
    keys.execute("UPDATE hub.credential SET updated_at = %s WHERE id = %s", before, record)
    _finds_nothing(keys, first)
    causes = "SELECT recovery_cause FROM hub.session WHERE task_id = %s ORDER BY created_at, id"
    assert keys.rows(causes, task) == [(None,), (decision.UNAVAILABLE,)]
    assert _combinations(keys, task) == ([(CODEX, "subscription", True)] if kind == SECOND else [])


@both
@pytest.mark.parametrize("older", [False, True], ids=["login", "own-attempt"])
@pytest.mark.parametrize("there", [False, True])
def test_a_hosted_orchestrator_tied_to_one_device_continues_only_by_what_that_one_opens(
    keys: Keys, monkeypatch: pytest.MonkeyPatch, kind: str, older: bool, there: bool
) -> None:
    """An operator tied the task to a device (`load.task_pin`): what another device opens starts nothing."""
    task, first = _orchestrator(keys)
    _beside(keys, task)
    tied = keys.issuer if there else keys.device
    keys.execute("UPDATE hub.task SET placement_device_id = %s WHERE id = %s", tied.id, task)
    monkeypatch.setattr(load, "pinned_tasks", lambda _connection, asked: {UUID(task)} & set(asked))
    if older:
        before = keys.hub.clock() - timedelta(hours=1)
        record = _only_there(keys, monkeypatch, kind, "further")
        keys.execute("UPDATE hub.credential SET updated_at = %s WHERE id = %s", before, record)
        _finds_nothing(keys, first)
    else:
        _finds_nothing(keys, first)
        _told(keys, kind, "further", _only_there(keys, monkeypatch, kind, "further"))
    assert len(_mains(keys, task)) == 1 + there


# --- a logout is no login ---


def _logged_out(keys: Keys, record: str) -> None:
    """The owner's client stored a version of `record` without a login (`logout`), as the routes keep it."""
    now = keys.hub.clock.advance(1)
    keys.execute("UPDATE hub.credential SET ended_version = version, updated_at = %s WHERE id = %s", now, record)


WAITS = pytest.mark.parametrize(
    ("hosted", "path"),
    [(False, "own"), (False, "released"), (True, "further"), (True, "released"), (True, "pool")],
    ids=["own", "released", "hosted-further", "hosted-released", "hosted-pool"],
)
"""Whether the task is a hosted orchestrator, and the way of the subscription that serves it (`_stored`; `own`: the
creator's primary record)."""
ENDED = pytest.mark.parametrize("ended", [False, True], ids=["login", "logout"])


def _waits(keys: Keys, hosted: bool) -> tuple[str, str]:
    """A task created while nobody had an access and its main session, which did not fail yet."""
    if hosted:
        return _orchestrator(keys)
    found = _new(keys)
    _features(keys, keys.device, *RUNS, PROGRAM_SESSIONS, PROGRAM_PERSONAL)
    return found


def _serves(keys: Keys, kind: str, path: str) -> str:
    """The subscription of `WAITS`; its record."""
    if path == "own":
        return _own(keys, kind, 10)
    if path == "pool":
        _platform(keys, keys.device)
    return _stored(keys, kind, path)


@both
@ENDED
@WAITS
def test_a_logout_before_the_failure_is_no_login(keys: Keys, kind: str, hosted: bool, path: str, ended: bool) -> None:
    """The session was created before the logout and reports its missing access after it. Red before: the logout stored
    a newer version of the record than the session, so the hub took it for a login and started a hopeless attempt. A
    login older than the session still gives the platform's own attempt, and one after the logout continues the task."""
    task, first = _waits(keys, hosted)
    record, before = _serves(keys, kind, path), keys.hub.clock() - timedelta(hours=1)
    keys.execute("UPDATE hub.credential SET updated_at = %s WHERE id = %s", before, record)
    if ended:
        _logged_out(keys, record)
    _finds_nothing(keys, first)
    assert len(_mains(keys, task)) == 1 + (not ended)
    if ended:
        _told(keys, kind, path, record)
        assert len(_mains(keys, task)) == 2


@both
@ENDED
@WAITS
def test_a_logout_after_the_failure_uses_up_no_waiting_attempt(
    keys: Keys, kind: str, hosted: bool, path: str, ended: bool
) -> None:
    """A login marked the owner of the task that waits, and the owner logged out before the worker came to it. Red
    before: the logout moved the time of the record on, so the attempt started without an access."""
    task, first = _waits(keys, hosted)
    _finds_nothing(keys, first)
    record = _serves(keys, kind, path)
    _told(keys, kind, path, record, ended=ended)
    assert len(_mains(keys, task)) == 1 + (not ended)
    assert keys.rows("SELECT count(*) FROM hub.model_retry_due WHERE done_at IS NULL") == [(0,)]
    if ended:
        _told(keys, kind, path, record)
        assert len(_mains(keys, task)) == 2


@both
def test_a_logout_leaves_the_login_of_the_other_program(keys: Keys, kind: str) -> None:
    """The hub counts each record alone: beside a logged-out subscription one of the other program continues the
    task."""
    task, first = _waits(keys, False)
    _logged_out(keys, _own(keys, kind, 10))
    before = keys.hub.clock() - timedelta(hours=1)
    keys.execute("UPDATE hub.credential SET updated_at = %s WHERE id = %s", before, _own(keys, OTHER[kind], 10))
    _finds_nothing(keys, first)
    assert len(_mains(keys, task)) == 2


# --- the next session of one a move released ---


@both
@pytest.mark.parametrize("device_alone", [False, True])
def test_the_next_session_after_a_released_one_chooses_the_program_again(
    keys: Keys, monkeypatch: pytest.MonkeyPatch, kind: str, device_alone: bool
) -> None:
    """A move asked the device for the session, which failed for want of an access while it was stopping: neither the
    login nor the platform's own attempt continues it, the carry-over does (`prompts.carry_over`). Red before: on the
    program the hub had chosen without any access. A refusal of the device alone keeps the program."""
    task, first = _new(keys)
    _hub_gave(keys, task, OTHER[kind])
    before = keys.hub.clock() - timedelta(hours=1)
    keys.execute("UPDATE hub.credential SET updated_at = %s WHERE id = %s", before, _own(keys, kind, 10))
    _desk(keys).walk(first, "vm_assigning")
    _desk(keys).transition(first, "stopping", prompts.MOVE_REASON)
    keys.hub.clock.advance(1)
    monkeypatch.setattr(health, "device_access", lambda _connection, _session: device_alone)
    _desk(keys).transition(first, "failed", combinations.UNAVAILABLE)
    moved = "SELECT moved_from::text, recovery_cause FROM hub.session WHERE task_id = %s ORDER BY created_at, id"
    assert keys.rows(moved, task) == [(None, None), (first, None)]
    assert _pin(keys, task) == (PROGRAM[OTHER[kind] if device_alone else kind], "subscription", True)


@both
def test_a_device_counts_only_with_its_own_key_and_program(keys: Keys, kind: str) -> None:
    """Each device alone, never what several have together: the one that holds the organization's key does not run the
    second program, and the one that runs it does not hold the key. The first program needs no feature, so there the
    device with the key serves."""
    task, first = _orchestrator(keys, chosen=kind)
    _beside(keys, task)
    _features(keys, keys.issuer, *(name for name in RUNS if name != CODEX_RUNTIME))
    _finds_nothing(keys, first)
    org_further(keys, keys.bill.scene.admin, 10, kind, holder=keys.issuer)
    [(reason,)] = keys.rows("SELECT state_reason FROM hub.session WHERE id = %s", first)
    with keys.hub.pool.connection() as connection:
        facts = model_kinds.facts_of(connection, UUID(first), reason)
        found = model_kinds.pooled(connection, {UUID(first): facts})
    assert found == ({UUID(first): model_kinds.Served(True)} if kind == FIRST else {})


# --- an own login beside what an organization serves ---


def _logs_in(keys: Keys, kind: str, way: str, task: str) -> None:
    """The writer stores a subscription of `kind`: by its kind, by the ID of their own record, or as a further record
    released to the task's organization."""
    if way == "kind":
        _connected(keys, kind)
    elif way == "id":
        _told(keys, kind, "own", _own(keys, kind, 10))
    else:
        [(org,)] = keys.rows("SELECT org_id::text FROM hub.task WHERE id = %s", task)
        writer = keys.bill.scene.writer.id
        record = _further(keys, writer, 10, fetched=keys.hub.clock(), orgs=[org], kind=kind)
        _told(keys, kind, "released", record)


@both
@pytest.mark.parametrize("usable", [False, True])
@pytest.mark.parametrize("way", ["kind", "id", "further", "start"])
def test_an_own_login_continues_a_hosted_orchestrator_only_in_a_program_its_device_uses_it_for(
    keys: Keys, kind: str, way: str, usable: bool
) -> None:
    """The organization holds a logged-out subscription of `kind` alone: its device still walks that one in that
    program, never the owner's own login, and uses an own login of the other program. The credential that was written
    decides, however it was written, also while the start ran (`start`)."""
    task, first = _orchestrator(keys)
    _logged_out(keys, org_further(keys, keys.bill.scene.admin, 10, kind))
    login = OTHER[kind] if usable else kind
    if way == "start":
        record, now = _own(keys, login, 10), keys.hub.clock.advance(1)
        keys.execute("UPDATE hub.credential SET updated_at = %s WHERE id = %s", now, record)
        _finds_nothing(keys, first)
    else:
        _finds_nothing(keys, first)
        assert _mains(keys, task) == [first]
        _logs_in(keys, login, way, task)
    assert len(_mains(keys, task)) == 1 + usable
    if usable:  # the first program is pinned beside the logged-out subscription of the second one
        assert _combinations(keys, task) == [(PROGRAM[login], "subscription", True)]


@pytest.mark.parametrize(("kind", "runs"), [(SECOND, False), (SECOND, True), (FIRST, False)])
def test_an_own_login_counts_only_while_a_device_without_an_organization_runs_its_program(
    keys: Keys, kind: str, runs: bool
) -> None:
    """One device serves the orchestrator with an older subscription of the organization, of the other program; on the
    other one no organization serves, and it runs the second program only with `runs`. Red before: that device counted
    for a login of either program. Every device runs the first program, so an own login of it always counts there."""
    task, first = _orchestrator(keys)
    _beside(keys, task)
    # only the device that gets the key with the record below opens what the organization holds
    keys.execute("DELETE FROM hub.key_wrap WHERE scope = 'cred' AND recipient_id = %s", keys.issuer.id)
    if not runs:
        _features(keys, keys.issuer, *(name for name in RUNS if name != CODEX_RUNTIME), PROGRAM_PERSONAL)
    _finds_nothing(keys, first)
    [(reason, created)] = keys.rows("SELECT state_reason, created_at FROM hub.session WHERE id = %s", first)
    record = org_further(keys, keys.bill.scene.admin, 10, OTHER[kind])
    before = created - timedelta(hours=1)
    keys.execute("UPDATE hub.credential SET updated_at = %s WHERE id = %s", before, record)
    counts = runs or kind == FIRST
    with keys.hub.pool.connection() as connection:
        facts = model_kinds.facts_of(connection, UUID(first), reason)
        found = model_kinds.pooled(connection, {UUID(first): facts}, since_start=True)[UUID(first)]
        assert (found.counts, kind in found.own, KEYS[kind] in found.own) == (False, counts, counts)
        # the older subscription of the organization is one the platform could not use
        assert model_kinds.pooled(connection, {UUID(first): facts}) == {UUID(first): model_kinds.Served(True)}
    _connected(keys, kind)
    assert len(_mains(keys, task)) == 1 + counts


# --- a logged-out subscription and the choice of the program ---


LOGGED_OUT = pytest.mark.parametrize("path", ["own", "further", "released"])
"""Whose subscription the owner logged out of (`_serves`): the creator's own one, one of the organization, or one a
person released for it."""


@both
@LOGGED_OUT
def test_a_logged_out_subscription_never_wins_over_one_of_the_other_program(keys: Keys, kind: str, path: str) -> None:
    """Red before: the fuller share left of a record without a login still brought its program, whose session then found
    no access."""
    _features(keys, keys.device, *RUNS, PROGRAM_PERSONAL)
    ended, valid = _serves(keys, kind, path), _shared(keys, OTHER[kind], 90)
    assert _decided(keys) == (PROGRAM[kind], "subscription")
    _logged_out(keys, ended)
    task, session = _new(keys)
    assert _pin(keys, task) == (PROGRAM[OTHER[kind]], "subscription", True)
    assert _order(keys, session)[:3] == ("subscription", SHARED, valid)


@both
@pytest.mark.parametrize("path", ["further", "released"])
def test_a_logged_out_subscription_of_the_organization_never_wins_over_an_own_one(
    keys: Keys, kind: str, path: str
) -> None:
    _settings(keys, own_to_dfx=True)
    _features(keys, keys.device, *RUNS, PROGRAM_PERSONAL)
    _own(keys, OTHER[kind], 90)
    ended = _serves(keys, kind, path)
    assert _decided(keys) == (PROGRAM[kind], "subscription")
    _logged_out(keys, ended)
    task, session = _new(keys)
    assert _pin(keys, task) == (PROGRAM[OTHER[kind]], "subscription", True)
    assert _order(keys, session)[:2] == ("subscription", "own")


CROSSES = pytest.mark.parametrize("crossing", [False, True])
"""Whether the owner allows DFX access in the place of an own one (`fallback_own_to_dfx`)."""


@both
@CROSSES
@pytest.mark.parametrize("key", KINDS)
def test_a_logged_out_own_subscription_never_turns_into_an_own_api_key(
    keys: Keys, kind: str, crossing: bool, key: str
) -> None:
    """It keeps the access kind as every own subscription that needs a login does; the crossing is about DFX access."""
    _settings(keys, own_to_dfx=crossing)
    ended = _own(keys, kind, 10)
    _record(keys, keys.bill.scene.writer.id, KEYS[key])
    assert _decided(keys) == (PROGRAM[kind], "subscription")
    _logged_out(keys, ended)
    assert _decided(keys) == (PROGRAM[FIRST], "subscription")


@both
@CROSSES
@LOGGED_OUT
@pytest.mark.parametrize("dfx", [False, True])
def test_a_logged_out_subscription_alone_brings_no_program(
    keys: Keys, kind: str, path: str, crossing: bool, dfx: bool
) -> None:
    """The first program on a subscription, also where the organization has DFX access: only the crossing lets that take
    the place of an own one, nothing that of one of the organization. Red before: the choice gave DFX access while its
    owner had only to log in again."""
    if dfx:
        _dfx(keys)
    _settings(keys, own_to_dfx=crossing)
    _features(keys, keys.device, *RUNS, PROGRAM_PERSONAL)
    ended = _serves(keys, kind, path)
    assert _decided(keys) == (PROGRAM[kind], "subscription")
    _logged_out(keys, ended)
    paid = dfx and crossing and path == "own"
    assert _decided(keys) == (PROGRAM[FIRST], "platform" if paid else "subscription")


@both
@CROSSES
def test_a_task_of_one_program_keeps_the_gate_of_a_logged_out_own_subscription(
    keys: Keys, kind: str, crossing: bool
) -> None:
    """The first program alone (`defaults.within`), and the second one a model named, which has no DFX access."""
    _dfx(keys)
    _settings(keys, own_to_dfx=crossing)
    _logged_out(keys, _own(keys, kind, 0))
    wg, writer, root = UUID(keys.bill.scene.wg), UUID(keys.bill.scene.writer.id), keys.hub.config.platform_root_key
    with keys.hub.pool.connection() as connection:
        first = defaults.within(connection, wg, writer, root, frozenset({PROGRAM[FIRST]}))[0]
        second = defaults.within(connection, wg, writer, root, None, model=MODEL[SECOND])[0]
    assert (first.program, first.kind) == (PROGRAM[FIRST], "platform" if crossing else "subscription")
    assert (second.program, second.kind) == (PROGRAM[SECOND], "subscription")


def _dfx_key(keys: Keys, org: str) -> None:
    """A live DFX key of `org` on the scene's device."""
    now = keys.hub.clock()
    keys.execute(
        "INSERT INTO hub.dfx_key (request_id, org_id, device_id, requested_at, issuer_device_id, key_ref, envelope,"
        " issued_at, booked_micro_usd) VALUES (%s, %s, %s, %s, %s, 'dfx-choice', 'AAAA', %s, 10)",
        new_id(),
        org,
        keys.device.id,
        now,
        keys.issuer.id,
        now,
    )


def _logs_in_again(keys: Keys, ended: str, kind: str, login: str) -> None:
    """The writer logs in to their own subscription of `login`: to `ended`, which is one of `kind`, or to a new one."""
    _told(keys, login, "own", ended if login == kind else _own(keys, login, 10))


LOGIN = pytest.mark.parametrize("login", KINDS)


@both
@CROSSES
@LOGIN
def test_a_new_task_beside_a_logged_out_own_subscription_waits_for_a_login(
    keys: Keys, kind: str, crossing: bool, login: str
) -> None:
    """Without the crossing no DFX access, and a login of either program continues the task on that program."""
    _dfx_key(keys, keys.org)
    _settings(keys, own_to_dfx=crossing)
    ended = _own(keys, kind, 10)
    _logged_out(keys, ended)
    task, first = _new(keys)
    assert _pin(keys, task) == (PROGRAM[FIRST], "platform" if crossing else "subscription", True)
    if crossing:
        assert _order(keys, first)[0] == "platform"
        return
    assert (_order(keys, first)[0], _order(keys, first)[3]["detail"]) == (None, combinations.CREDENTIAL)
    _fails(keys, first)
    assert _mains(keys, task) == [first]
    _logs_in_again(keys, ended, kind, login)
    [_failed, second] = _mains(keys, task)
    assert _pin(keys, task) == (PROGRAM[login], "subscription", True)
    assert _order(keys, second)[:2] == ("subscription", "own")


@both
@CROSSES
@LOGIN
@pytest.mark.parametrize("hosted", [False, True])
def test_the_renewed_choice_keeps_the_gate_of_a_logged_out_own_subscription(
    keys: Keys, kind: str, crossing: bool, login: str, hosted: bool
) -> None:
    """The organization got its DFX key and the owner logged in and out since the start failed. A hosted orchestrator
    of the first program gets no pin: its walk keeps the gate itself, beside a logged-out one of either program."""
    task, first = _waits(keys, hosted)
    _finds_nothing(keys, first)
    [(org,)] = keys.rows("SELECT org_id::text FROM hub.task WHERE id = %s", task)
    _dfx_key(keys, org)
    _settings(keys, own_to_dfx=crossing)
    ended = _own(keys, kind, 10)
    _logged_out(keys, ended)
    with keys.hub.pool.connection() as connection, connection.transaction():
        row = lock_task(connection, UUID(task))
        assert row is not None
        rechoice.choose_again(connection, row, keys.hub.clock())
    pinned = [(PROGRAM[FIRST], "platform" if crossing else "subscription", True)]
    assert _combinations(keys, task) == ([] if hosted else pinned)
    _logs_in_again(keys, ended, kind, login)
    if crossing and not hosted:  # it runs on DFX access, which no login replaces
        assert _mains(keys, task) == [first]
        return
    [_failed, second] = _mains(keys, task)
    chosen = [(PROGRAM[login], "subscription", True)]
    assert _combinations(keys, task) == ([] if hosted and login == FIRST else chosen)
    assert _order(keys, second)[:2] == ("subscription", "own")


@both
@CROSSES
def test_a_new_hosted_orchestrator_beside_a_logged_out_own_subscription_takes_no_paid_access(
    keys: Keys, kind: str, crossing: bool
) -> None:
    """No organization serves it, so it walks its owner's accesses. Red before: beside a logged-out subscription of the
    second program its walk, which reads the first program's records, went on to DFX access."""
    task, first = _orchestrator(keys)
    _settings(keys, own_to_dfx=crossing)
    _logged_out(keys, _own(keys, kind, 10))
    _created(keys, task)
    assert _combinations(keys, task) == []
    _decided_again(keys, first)
    assert _order(keys, first)[0] == ("platform" if crossing else None)


def _created(keys: Keys, task: str, model: str | None = None) -> None:
    """The hosted orchestrator gets the combination of a new one, whose request names `model`, its private organization
    a live DFX key before."""
    [(org, wg)] = keys.rows(
        "SELECT o.id::text, o.default_wg FROM hub.org o JOIN hub.task t ON t.org_id = o.id WHERE t.id = %s", task
    )
    _dfx_key(keys, org)
    config, now = keys.hub.config, keys.hub.clock()
    creator = pinning.Creator(UUID(keys.bill.scene.writer.id), config.platform_root_key, now=now)
    with keys.hub.pool.connection() as connection, connection.transaction():
        found, chosen = pinning.for_new_task(
            connection, wg, pinning.NONE, model, config.model_catalog, creator=creator, orchestrator=True
        )
        if found is not None:
            pinning.store(connection, UUID(task), found, now)
    if model is not None:
        keys.execute("UPDATE hub.task SET model_id = %s WHERE id = %s", chosen, task)


def _old_key(keys: Keys, kind: str) -> None:
    """The writer's API key of the program of `kind`, stored an hour ago: `_record` alone dates it after every session
    of the test, which counts as one that arrived while the session started (`model_retry.planned`)."""
    writer, before = keys.bill.scene.writer.id, keys.hub.clock() - timedelta(hours=1)
    _record(keys, writer, KEYS[kind])
    keys.execute(
        "UPDATE hub.credential SET updated_at = %s WHERE owner_id = %s AND kind = %s", before, writer, KEYS[kind]
    )


@both
@CROSSES
@LOGIN
def test_no_ordinary_task_runs_on_an_own_api_key_beside_a_logged_out_own_subscription(
    keys: Keys, kind: str, crossing: bool, login: str
) -> None:
    """The owner holds an API key of both programs and the organization has DFX access: the session gets no access, the
    platform makes no attempt of its own, and a login of either program continues the task on it. Red before: the keys
    counted for the platform's own attempts, which found no access either."""
    _settings(keys, own_to_dfx=crossing)
    ended = _own(keys, kind, 10)
    _logged_out(keys, ended)
    for name in KINDS:
        _old_key(keys, name)
    _dfx_key(keys, keys.org)
    task, first = _new(keys)
    assert _pin(keys, task) == (PROGRAM[FIRST], "subscription", True)
    assert (_order(keys, first)[0], _order(keys, first)[3]["detail"]) == (None, combinations.CREDENTIAL)
    _fails(keys, first)
    assert _mains(keys, task) == [first]
    _logs_in_again(keys, ended, kind, login)
    [_failed, second] = _mains(keys, task)
    assert _pin(keys, task) == (PROGRAM[login], "subscription", True)
    assert _order(keys, second)[:2] == ("subscription", "own")


@both
@pytest.mark.parametrize("key", KINDS)
@pytest.mark.parametrize("hosted", [False, True])
@pytest.mark.parametrize("ended", [False, True])
@pytest.mark.parametrize("when", ["older", "meanwhile", "later"])
def test_an_own_api_key_starts_no_ordinary_task_beside_a_logged_out_own_subscription(
    keys: Keys, kind: str, *, key: str, hosted: bool, ended: bool, when: str
) -> None:
    """A key older than the session (`recovery.planned`), one stored while it started (`model_retry.planned`) and one
    stored after it failed. A hosted orchestrator takes the key in the place of that subscription, and without such a
    one every task does. Red before: an ordinary task got attempts that found no access."""
    task, first = _waits(keys, hosted)
    if ended:
        _logged_out(keys, _own(keys, kind, 10))
    if when == "older":
        _old_key(keys, key)
    elif when == "meanwhile":
        _record(keys, keys.bill.scene.writer.id, KEYS[key])
    _finds_nothing(keys, first)
    if when == "later":
        assert _mains(keys, task) == [first]
        assert _connected(keys, key, "api_key") == 0
    assert len(_mains(keys, task)) == 1 + (hosted or not ended)


def _paid(keys: Keys, task: str) -> bool:
    """A session of the task was ever ordered onto DFX access."""
    found = (
        "SELECT count(*) FROM hub.access_decision d JOIN hub.session s ON s.id = d.session_id"
        " WHERE s.task_id = %s AND d.kind = 'platform'"
    )
    return keys.rows(found, task) != [(0,)]


OWN_KEY = pytest.mark.parametrize("key", KINDS)
"""The program of the owner's own API key."""


@both
@OWN_KEY
@pytest.mark.parametrize(("crossing", "opened"), [(False, True), (True, True), (False, False)])
def test_a_new_hosted_orchestrator_beside_a_logged_out_own_subscription_goes_on_to_an_own_api_key(
    keys: Keys, kind: str, key: str, crossing: bool, opened: bool
) -> None:
    """A key needs no consent, of whichever program the two are. One its device cannot open keeps the session off DFX
    access all the same."""
    task, first = _orchestrator(keys)
    _settings(keys, own_to_dfx=crossing)
    _logged_out(keys, _own(keys, kind, 10))
    _record(keys, keys.bill.scene.writer.id, KEYS[key])
    if not opened:
        _sealed(keys)
    _created(keys, task)
    assert _combinations(keys, task) == ([(PROGRAM[SECOND], "api_key", True)] if key == SECOND else [])
    _decided_again(keys, first)
    assert _order(keys, first)[:2] == (("api_key", "own") if opened else (None, None))
    assert not _paid(keys, task)


@both
@OWN_KEY
def test_a_logout_after_the_start_leads_a_hosted_orchestrator_to_an_own_api_key(
    keys: Keys, monkeypatch: pytest.MonkeyPatch, kind: str, key: str
) -> None:
    """The walk of the first program without a pin takes the key of its own program at once. Any other session finds
    none and never worked, so its next attempt chooses again and takes the key. Never DFX access."""
    monkeypatch.setattr(notice_placement, "waiting", lambda _connection, _owner: True)
    task, first = _orchestrator(keys)
    ended = _own(keys, kind, 10)
    _record(keys, keys.bill.scene.writer.id, KEYS[key])
    _created(keys, task)
    assert _combinations(keys, task) == ([(PROGRAM[SECOND], "subscription", True)] if kind == SECOND else [])
    _decided_again(keys, first)
    assert _order(keys, first)[:2] == ("subscription", "own")
    _logged_out(keys, ended)
    _decided_again(keys, first)
    if kind == key == FIRST:
        assert _order(keys, first)[:2] == ("api_key", "own")
        assert _combinations(keys, task) == []
    else:
        _finds_nothing(keys, first)
        if kind == SECOND:  # a pinned one kept its order (`access._holds`), which names no missing credential
            _started(keys, task, _notices)
        assert len(_mains(keys, task)) == 2
        assert _combinations(keys, task) == [(PROGRAM[key], "api_key", True)]
    assert not _paid(keys, task)


def _continued(keys: Keys, session: str, ended: str, kind: str, login: str) -> None:
    """The hosted orchestrator's `session` finds no access and nothing starts by itself; a login of either program
    continues the task on it. No session of it ever got DFX access."""
    [(task,)] = keys.rows("SELECT task_id::text FROM hub.session WHERE id = %s", session)
    before = _mains(keys, task)
    _finds_nothing(keys, session)
    assert _mains(keys, task) == before
    _logs_in_again(keys, ended, kind, login)
    [*earlier, after] = _mains(keys, task)
    assert earlier == before
    assert _order(keys, after)[:2] == ("subscription", "own")
    assert not _paid(keys, task)


@both
@CROSSES
@LOGIN
@pytest.mark.parametrize("ran", [False, True])
def test_a_deleted_api_key_opens_no_paid_access_beside_a_logged_out_own_subscription(
    keys: Keys, kind: str, crossing: bool, login: str, ran: bool
) -> None:
    """The key goes before the first session is placed, or after that one ran on it: then it stays with its provider
    family, and the task's next session, which takes over the waiting prompt, walks anew. Red before: beside a
    logged-out subscription of the second program the walk went on to DFX access without the crossing."""
    task, session = _orchestrator(keys)
    _settings(keys, own_to_dfx=crossing)
    ended = _own(keys, kind, 10)
    _logged_out(keys, ended)
    writer = keys.bill.scene.writer.id
    _record(keys, writer, KEYS[FIRST])
    _created(keys, task)
    assert _combinations(keys, task) == []
    if ran:
        _decided_again(keys, session)
        assert _order(keys, session)[:2] == ("api_key", "own")
    keys.execute("DELETE FROM hub.credential WHERE owner_id = %s AND kind = %s", writer, KEYS[FIRST])
    _decided_again(keys, session)
    if ran:
        assert _order(keys, session)[0] is None
        _finds_nothing(keys, session)
        session = _started(keys, task, _guards)
    assert _order(keys, session)[0] == ("platform" if crossing else None)
    if not crossing:
        _continued(keys, session, ended, kind, login)


@both
@CROSSES
@LOGIN
def test_a_logout_after_the_start_opens_no_paid_access(keys: Keys, kind: str, crossing: bool, login: str) -> None:
    """The session that ran on the subscription keeps its provider family, and the task's next one, which takes over the
    waiting prompt, walks anew. With the crossing the first program goes on to DFX access; the second one is pinned and
    has none."""
    task, first = _orchestrator(keys)
    _settings(keys, own_to_dfx=crossing)
    ended = _own(keys, kind, 10)
    _created(keys, task)
    _decided_again(keys, first)
    assert _order(keys, first)[:2] == ("subscription", "own")
    _logged_out(keys, ended)
    _decided_again(keys, first)
    assert not _paid(keys, task)
    _finds_nothing(keys, first)
    second = _started(keys, task, _guards)
    assert _order(keys, second)[0] == ("platform" if crossing and kind == FIRST else None)
    if not crossing:
        _continued(keys, second, ended, kind, login)


@CROSSES
@pytest.mark.parametrize("path", ["further", "released"])
def test_a_logout_of_the_organization_after_the_start_opens_no_paid_access(
    keys: Keys, crossing: bool, path: str
) -> None:
    """The orchestrator was created without a pin, before the organization had the subscription. One of the first
    program serves it also without a login, whatever the crossing says."""
    task, first = _orchestrator(keys)
    _settings(keys, own_to_dfx=crossing)
    _created(keys, task)
    assert _combinations(keys, task) == []
    _logged_out(keys, _serves(keys, FIRST, path))
    _decided_again(keys, first)
    assert _order(keys, first)[0] is None


@pytest.mark.parametrize("path", ["own", "further"])
def test_a_later_login_of_the_second_program_keeps_the_paid_access_of_an_orchestrator_that_worked(
    keys: Keys, path: str
) -> None:
    """It never chooses its program again, so without DFX access it would get no access any more."""
    task, first = _orchestrator(keys)
    _created(keys, task)
    _decided_again(keys, first)
    assert _order(keys, first)[0] == "platform"
    _working(keys, first)
    assert keys.rows("SELECT first_working_at IS NOT NULL FROM hub.session WHERE id = %s", first) == [(True,)]
    _serves(keys, SECOND, path)
    keys.hub.clock.advance(1)
    _desk(keys).transition(first, "failed", decision.UNAVAILABLE)
    assert _mains(keys, task) == [first]
    second = _started(keys, task, _guards)
    assert _combinations(keys, task) == []
    assert _order(keys, second)[0] == "platform"


def test_a_named_model_of_the_first_program_starts_on_paid_access_beside_a_login_of_the_second(keys: Keys) -> None:
    """The model decided the program, so the owner's only access, a subscription of the other one, serves nothing."""
    task, first = _orchestrator(keys)
    _own(keys, SECOND, 10)
    _created(keys, task, keys.hub.config.model_catalog.platform_default)  # one that DFX access runs
    assert _combinations(keys, task) == []
    _decided_again(keys, first)
    assert _order(keys, first)[0] == "platform"


@both
@CROSSES
def test_the_model_picker_bars_paid_access_beside_a_logged_out_own_subscription(
    keys: Keys, kind: str, crossing: bool
) -> None:
    """As the walk does, of whichever program the subscription is."""
    _dfx_key(keys, keys.org)
    _settings(keys, own_to_dfx=crossing)

    def platform() -> set[tuple[bool, str | None]]:
        response = stored_models(keys.hub, keys.bill.scene.writer, keys.org)
        assert response.status_code == 200, response.text
        listed = [entry for model in response.json()["models"] for entry in model["access"]]
        found = {(entry["available"], entry["reason"]) for entry in listed if entry["kind"] == "platform"}
        return found - {(False, "not_offered")}

    assert platform() == {(True, None)}
    _logged_out(keys, _own(keys, kind, 10))
    assert platform() == {(True, None) if crossing else (False, "dfx_setting")}


@both
@OWN_KEY
@pytest.mark.parametrize("other", ["offline", "unfit"])
def test_a_stored_api_key_continues_a_hosted_orchestrator_beside_a_logged_out_own_subscription(
    keys: Keys, kind: str, key: str, other: str
) -> None:
    """Whatever the other device of the workgroup is: offline, or online without the second program."""
    task, first = _orchestrator(keys)
    if other == "offline":
        _features(keys, keys.issuer, *RUNS, PROGRAM_SESSIONS)
    else:
        _features(keys, keys.issuer, *(name for name in RUNS if name != CODEX_RUNTIME))
        _desk(keys).online(keys.issuer)
    _logged_out(keys, _own(keys, kind, 10))
    _created(keys, task)
    _decided_again(keys, first)
    _finds_nothing(keys, first)
    assert _mains(keys, task) == [first]
    assert _connected(keys, key, "api_key") == 0
    [_failed, second] = _mains(keys, task)
    assert _combinations(keys, task) == ([(PROGRAM[key], "api_key", True)] if key == SECOND else [])
    assert _order(keys, second)[:2] == ("api_key", "own")
    assert not _paid(keys, task)


@both
@pytest.mark.parametrize("preference", ["auto", "api_key"])
@pytest.mark.parametrize("hosted", [False, True])
def test_a_task_that_may_take_an_own_api_key_keeps_the_platforms_own_attempt(
    keys: Keys, kind: str, preference: str, hosted: bool
) -> None:
    """The key is older than the session, so no write continues the task: without a logged-out subscription, and beside
    one for an owner who prefers API keys."""
    _settings(keys, preference)
    if preference == "api_key":
        _logged_out(keys, _own(keys, kind, 10))
    task, first = _waits(keys, hosted)
    _old_key(keys, kind)
    _finds_nothing(keys, first)
    causes = "SELECT recovery_cause IS NOT NULL FROM hub.session WHERE task_id = %s ORDER BY created_at, id"
    assert keys.rows(causes, task) == [(False,), (True,)]
    pinned = kind == SECOND or not hosted
    assert _combinations(keys, task) == ([(PROGRAM[kind], "api_key", True)] if pinned else [])


@pytest.mark.parametrize("offline", [False, True])
def test_a_logged_out_subscription_no_device_runs_the_program_of_keeps_no_task_from_an_api_key(
    keys: Keys, offline: bool
) -> None:
    """The choice takes the key then, so its write continues the task, also while an offline device would run the
    program. Every device runs the first program."""
    without = tuple(name for name in RUNS if name != CODEX_RUNTIME)
    _features(keys, keys.device, *without)
    _features(keys, keys.issuer, *(RUNS if offline else without))
    _logged_out(keys, _own(keys, SECOND, 10))
    task, first = _new(keys)
    assert _pin(keys, task) == (PROGRAM[FIRST], "subscription", True)
    _fails(keys, first)
    assert _connected(keys, FIRST, "api_key") == 0
    [_failed, second] = _mains(keys, task)
    assert _pin(keys, task) == (PROGRAM[FIRST], "api_key", True)
    assert _order(keys, second)[:2] == ("api_key", "own")


def _at_the_lock(monkeypatch: pytest.MonkeyPatch, module: Any, happens: Callable[[], object]) -> None:
    """`happens` once, while `module` waits for the lock of its next task."""
    real, left = module.lock_task, [happens]

    def locked(connection: Any, task: Any) -> Any:
        while left:
            left.pop()()
        return real(connection, task)

    monkeypatch.setattr(module, "lock_task", locked)


@both
@pytest.mark.parametrize("path", ["walk", "retry", "failure"])
def test_a_heartbeat_that_expires_before_the_lock_keeps_no_task_from_an_api_key(
    keys: Keys, monkeypatch: pytest.MonkeyPatch, kind: str, path: str
) -> None:
    """The one device that runs the second program goes offline while the worker's batch (`walk`), its repeat of the
    tasks whose attempt raised (`retry`) or the device's report of the failure (`failure`) waits for the task's lock.
    The task then goes on to the key, as when that device was offline before. Every device runs the first program, so
    beside a logged-out subscription of that one the task waits for a login on either side of the lock. Red before: the
    time was taken before the lock, so the key was left out, the write was used up and the task stayed failed."""
    desk, clock = _desk(keys), keys.hub.clock

    def nearly_expired() -> None:
        desk.online(keys.device, ROOM)
        desk.online(keys.issuer, seen=clock() - timedelta(seconds=binding.online_window() - 5))

    def raises() -> None:
        raise RuntimeError("the attempt fails")

    _features(keys, keys.device, *(name for name in RUNS if name != CODEX_RUNTIME))
    _features(keys, keys.issuer, *RUNS)
    _logged_out(keys, _own(keys, kind, 10))
    task, first = _new(keys)
    if path == "failure":
        _old_key(keys, FIRST)
        desk.walk(first, "vm_assigning")
        nearly_expired()
        _at_the_lock(monkeypatch, transitions, lambda: clock.advance(10))
        _reported(keys, first, "failed", combinations.UNAVAILABLE)
    else:
        _fails(keys, first)
        nearly_expired()
        _at_the_lock(monkeypatch, model_retry, raises if path == "retry" else lambda: clock.advance(10))
        assert _connected(keys, FIRST, "api_key") == 0
    if path == "retry":
        assert _mains(keys, task) == [first]
        clock.advance(model_retry.RETRY_BACKOFF.total_seconds() + 1)
        nearly_expired()
        _at_the_lock(monkeypatch, model_retry, lambda: clock.advance(10))
        model_retry.continue_later(desk.hub.app.state.hub, UUID(keys.bill.scene.writer.id))
        scheduler_signals.wait()
    goes_on = kind == SECOND
    assert len(_mains(keys, task)) == 1 + goes_on
    assert _pin(keys, task) == (PROGRAM[FIRST], "api_key" if goes_on else "subscription", True)


@both
@CROSSES
@pytest.mark.parametrize("hosted", [False, True])
def test_an_owner_who_prefers_api_keys_keeps_theirs_beside_a_logged_out_subscription(
    keys: Keys, kind: str, crossing: bool, hosted: bool
) -> None:
    task, first = _orchestrator(keys) if hosted else ("", "")
    _settings(keys, "api_key", own_to_dfx=crossing)
    _logged_out(keys, _own(keys, kind, 10))
    _record(keys, keys.bill.scene.writer.id, KEYS[kind])
    if hosted:
        _created(keys, task)
        _decided_again(keys, first)
    else:
        task, first = _new(keys)
    assert _order(keys, first)[:2] == ("api_key", "own")


@both
@pytest.mark.parametrize("hosted", [False, True])
def test_the_renewed_choice_leaves_out_a_logged_out_subscription(keys: Keys, kind: str, hosted: bool) -> None:
    """The same candidates before the next attempt as at the creation."""
    task, first = _waits(keys, hosted)
    _finds_nothing(keys, first)
    if hosted:
        _logged_out(keys, org_further(keys, keys.bill.scene.admin, 10, kind))
        _told(keys, OTHER[kind], "further", org_further(keys, keys.bill.scene.admin, 90, OTHER[kind]))
    else:
        _logged_out(keys, _own(keys, kind, 10))
        _own(keys, OTHER[kind], 90)
        response = _desk(keys).prompt(keys.bill.scene.writer, task)
        assert response.status_code == 200, response.text
    [_failed, second] = _mains(keys, task)
    assert _combinations(keys, task) == [(PROGRAM[OTHER[kind]], "subscription", True)]
    assert _order(keys, second)[:2] == ("subscription", SHARED if hosted else "own")


GIVEN = pytest.mark.parametrize("path", ["further", "released"])
"""A subscription of the organization, or one a person released for it."""


def _continues(keys: Keys, ended: str, kind: str, login: str, path: str, *, hosted: bool) -> str:
    """The writer or the organization logs in to a subscription of `login`: to `ended`, which is one of `kind`, or to a
    new one on `path`. Only a hosted orchestrator is continued by a login of the organization itself, so for any other
    task the writer logs in to their own then. The source of the access it gives."""
    if path == "further" and not hosted:
        _told(keys, login, "own", _own(keys, login, 10))
        return "own"
    _told(keys, login, path, ended if login == kind else _stored(keys, login, path))
    return SHARED


@both
@CROSSES
@LOGIN
@GIVEN
def test_a_new_task_beside_a_logged_out_subscription_of_the_organization_waits_for_a_login(
    keys: Keys, kind: str, crossing: bool, login: str, path: str
) -> None:
    """Never DFX access, whatever the crossing says, and a login of either program continues it on that program. Red
    before: the choice gave DFX access."""
    _dfx_key(keys, keys.org)
    _settings(keys, own_to_dfx=crossing)
    _features(keys, keys.device, *RUNS, PROGRAM_SESSIONS, PROGRAM_PERSONAL)
    ended = _serves(keys, kind, path)
    _logged_out(keys, ended)
    task, first = _new(keys)
    assert _pin(keys, task) == (PROGRAM[FIRST], "subscription", True)
    assert (_order(keys, first)[0], _order(keys, first)[3]["detail"]) == (None, combinations.CREDENTIAL)
    _fails(keys, first)
    assert _mains(keys, task) == [first]
    source = _continues(keys, ended, kind, login, path, hosted=False)
    [_failed, second] = _mains(keys, task)
    assert _pin(keys, task) == (PROGRAM[login], "subscription", True)
    assert _order(keys, second)[:2] == ("subscription", source)


@both
@LOGIN
@GIVEN
@pytest.mark.parametrize("hosted", [False, True])
def test_the_renewed_choice_keeps_the_kind_of_a_logged_out_subscription_of_the_organization(
    keys: Keys, kind: str, login: str, path: str, hosted: bool
) -> None:
    """The organization got its DFX key and the subscription lost its login since the start failed. A hosted
    orchestrator is pinned to the first program only beside a logged-out one of the second, which its walk does not
    read."""
    task, first = _waits(keys, hosted)
    _finds_nothing(keys, first)
    [(org,)] = keys.rows("SELECT org_id::text FROM hub.task WHERE id = %s", task)
    _dfx_key(keys, org)
    ended = _serves(keys, kind, path)
    _logged_out(keys, ended)
    with keys.hub.pool.connection() as connection, connection.transaction():
        row = lock_task(connection, UUID(task))
        assert row is not None
        rechoice.choose_again(connection, row, keys.hub.clock())
    pinned = [(PROGRAM[FIRST], "subscription", True)]
    assert _combinations(keys, task) == ([] if hosted and kind == FIRST else pinned)
    source = _continues(keys, ended, kind, login, path, hosted=hosted)
    [_failed, second] = _mains(keys, task)
    chosen = [(PROGRAM[login], "subscription", True)]
    assert _combinations(keys, task) == ([] if hosted and kind == login == FIRST else chosen)
    assert _order(keys, second)[:2] == ("subscription", source)


@both
@CROSSES
@GIVEN
def test_a_new_hosted_orchestrator_beside_a_logged_out_subscription_takes_no_paid_access(
    keys: Keys, kind: str, crossing: bool, path: str
) -> None:
    """Neither DFX access nor an API key of its owner. Red before: as if no organization served it, the owner's own
    accesses decided, and they went on to paid ones."""
    task, first = _orchestrator(keys)
    [(org, wg)] = keys.rows(
        "SELECT o.id::text, o.default_wg FROM hub.org o JOIN hub.task t ON t.org_id = o.id WHERE t.id = %s", task
    )
    _dfx_key(keys, org)
    _settings(keys, own_to_dfx=crossing)
    for name in KINDS:
        _record(keys, keys.bill.scene.writer.id, KEYS[name])
    _logged_out(keys, _serves(keys, kind, path))
    config, now = keys.hub.config, keys.hub.clock()
    creator = pinning.Creator(UUID(keys.bill.scene.writer.id), config.platform_root_key, now=now)
    with keys.hub.pool.connection() as connection, connection.transaction():
        found, _model = pinning.for_new_task(
            connection, wg, pinning.NONE, None, config.model_catalog, creator=creator, orchestrator=True
        )
        if found is not None:
            pinning.store(connection, UUID(task), found, now)
    assert _combinations(keys, task) == ([(PROGRAM[FIRST], "subscription", True)] if kind == SECOND else [])
    _decided_again(keys, first)
    assert _order(keys, first)[0] is None


def test_a_walk_with_paid_access_is_offered_a_logged_out_subscription_as_before(keys: Keys) -> None:
    """A task without a pin walks on to DFX access, so the logged-out subscription is not taken from it."""
    task, first = _new(keys)
    access_cases.unpinned(_desk(keys), task)
    _dfx_key(keys, keys.org)
    ended = _serves(keys, FIRST, "further")
    _logged_out(keys, ended)
    _decided_again(keys, first)
    assert _order(keys, first)[:3] == ("subscription", SHARED, ended)


COST = {"subscription": 0, "api_key": 1, "platform": 2}
"""The access kinds, the cheapest first."""


@both
@LOGGED_OUT
@CROSSES
@pytest.mark.parametrize("hosted", [False, True])
def test_a_logout_never_makes_the_access_kind_more_expensive(
    keys: Keys, kind: str, path: str, crossing: bool, hosted: bool
) -> None:
    """Every preference, without a paid access, with own API keys and with DFX access besides: the kind chosen beside
    the logged-out subscription costs no more than the one chosen while it held its login. Only the crossing, the
    owner's consent, lets DFX access take the place of an own one, and only a hosted orchestrator goes on to an own API
    key."""
    scene, config = keys.bill.scene, keys.hub.config
    _features(keys, keys.device, *RUNS, PROGRAM_SESSIONS, PROGRAM_PERSONAL)
    record = _serves(keys, kind, path)

    def cost(ended: bool) -> int:
        logout = "UPDATE hub.credential SET ended_version = CASE WHEN %s THEN version END WHERE id = %s"
        keys.execute(logout, ended, record)
        asked = choice.Asked(
            UUID(scene.writer.id), UUID(keys.org), UUID(scene.wg), config.platform_root_key, keys.hub.clock()
        )
        with keys.hub.pool.connection() as connection:
            if hosted:
                return COST[hosted_choice.combination(connection, asked).kind]
            return COST[choice.decide(connection, asked, combinations.FULL_PROGRAMS).kind]

    def nothing() -> None:
        """No paid access besides."""

    def own_keys() -> None:
        for name in KINDS:
            _record(keys, scene.writer.id, KEYS[name])

    dearer: set[tuple[str, int]] = set()
    for paid in (nothing, lambda: _dfx_key(keys, keys.org), own_keys):
        paid()
        for preference in ("auto", "subscription", "api_key", "platform"):
            _settings(keys, preference, own_to_dfx=crossing)
            if (without := cost(True)) > cost(False):
                dearer.add((preference, without))
    allowed = {("auto", COST["platform"])} if crossing else set()
    allowed |= {("auto", COST["api_key"])} if hosted else set()
    assert dearer == (allowed if path == "own" else set())


# --- a person's follow-up after a released session ---


@both
@pytest.mark.parametrize("changed", [False, True])
def test_a_follow_up_after_a_released_session_leaves_the_stored_target_with_the_program(
    keys: Keys, monkeypatch: pytest.MonkeyPatch, kind: str, changed: bool
) -> None:
    """A move released the session, which failed for want of an access, and its end created no next one, so the
    follow-up continues the move (`prompts.pending_move`). Red before: it went to the stored target although the hub had
    chosen another program than the one the target was found for; the scheduler places it then."""
    task, first = _new(keys)
    _hub_gave(keys, task, OTHER[kind])
    _fails(keys, first)
    now = keys.hub.clock()
    keys.execute(
        "UPDATE hub.session SET release_requested_at = %s, release_closed_at = %s, release_outcome = 'releasing',"
        " release_cut = false, release_need_mib = 0, release_target = %s WHERE id = %s",
        now,
        now,
        keys.issuer.id,
        first,
    )
    _own(keys, kind, 10)
    if not changed:  # the program was chosen among the accesses there are before the follow-up
        with keys.hub.pool.connection() as connection, connection.transaction():
            row = lock_task(connection, UUID(task))
            assert row is not None
            assert rechoice.choose_again(connection, row, now)
    asked: list[str | None] = []

    def pick(_connection: Any, _plan: Any, _now: datetime, *, prefer: str | None = None) -> Placement:
        asked.append(prefer)
        return Placement(str(prefer), 0)

    monkeypatch.setattr(room, "pick", pick)
    keys.hub.clock.advance(1)
    response = _desk(keys).prompt(keys.bill.scene.writer, task)
    assert response.status_code == 200, response.text
    assert _pin(keys, task) == (PROGRAM[kind], "subscription", True)
    assert asked == ([] if changed else [keys.issuer.id])
    placed = "SELECT device_id::text, moved_from::text FROM hub.session WHERE id = %s"
    where = keys.device.id if changed else keys.issuer.id
    assert keys.rows(placed, response.json()["session_id"]) == [(where, first)]


@both
def test_the_notices_of_a_hosted_orchestrator_start_it_with_the_program_chosen_again(
    keys: Keys, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    """The monitor sweep places it for a waiting notice (`monitorops.orchestrator.place`). Red before: on the program it
    had, and without asking which device runs it."""
    task, first = _orchestrator(keys, chosen=OTHER[kind])
    _finds_nothing(keys, first)
    record = org_further(keys, keys.bill.scene.admin, 10, kind)
    monkeypatch.setattr(notice_placement, "waiting", lambda _connection, _owner: True)
    second = _started(keys, task, _notices)
    assert _combinations(keys, task) == [(PROGRAM[kind], "subscription", True)]
    assert _runs(keys, second)[2] == keys.device.id
    assert _order(keys, second)[:3] == ("subscription", SHARED, record)


@pytest.mark.parametrize("state", ["open", "named", "alive", "worked"])
def test_the_database_changes_only_a_choice_that_is_open(keys: Keys, state: str) -> None:
    """The trigger `task_combination_fixed`: the hub's own choice, a failure for want of an access and no work. Who
    chose never changes."""
    task, session = _new(keys, **(_combination(FIRST) if state == "named" else {}))
    if state == "worked":
        _desk(keys).transition(_working(keys, session), "failed", combinations.UNAVAILABLE)
    elif state != "alive":
        _fails(keys, session)
    change = "UPDATE hub.task_combination SET agent_program = %s, provider_family = %s WHERE task_id = %s"
    if state == "open":
        keys.execute(change, PROGRAM[SECOND], FAMILY[SECOND], task)
    else:
        with pytest.raises(psycopg.errors.RaiseException, match="never changes"):
            keys.execute(change, PROGRAM[SECOND], FAMILY[SECOND], task)
    assert _pin(keys, task)[0] == PROGRAM[SECOND if state == "open" else FIRST]
    with pytest.raises(psycopg.errors.RaiseException, match="never changes"):
        keys.execute("UPDATE hub.task_combination SET by_hub = NOT by_hub WHERE task_id = %s", task)


# --- a task a session captures ---


def _captured(keys: Keys) -> str:
    """The task a session captures with `task.capture`."""
    ops = keys.bill.meter.ops
    _asking, session = ops.session()
    keys.hub.clock.advance(1)  # after every reading and placement before it (`_new`)
    return str(test_task_capture._capture(ops, session, f"hub/{new_id()}")[1])


@both
def test_a_task_a_session_captures_takes_part_like_every_new_task(keys: Keys, kind: str) -> None:
    """No captured task is left without a program: it takes the best free subscription's, else the admin's default with
    its model."""
    _repo(keys.bill.meter.ops)
    _shared(keys, kind, 10)
    _shared(keys, OTHER[kind], 60)
    assert _pin(keys, _captured(keys)) == (PROGRAM[kind], "subscription", True)
    family = "openai" if kind == SECOND else "claude"
    default = {"agent_program": PROGRAM[kind], "provider_family": family, "access_kind": "subscription"}
    assert _put(keys, {**default, "model_id": MODEL[kind]}).status_code == 200
    task = _captured(keys)
    assert _pin(keys, task) == (PROGRAM[kind], "subscription", False)
    assert keys.rows("SELECT model_id FROM hub.task WHERE id = %s", task) == [(MODEL[kind],)]


@both
def test_a_captured_task_never_keeps_a_model_the_catalog_no_longer_has(keys: Keys, kind: str) -> None:
    """The admin's default is checked as for `POST /v1/tasks` (`pinning.for_new_task`)."""
    ops = keys.bill.meter.ops
    _repo(ops)
    family = "openai" if kind == SECOND else "claude"
    default = {"agent_program": PROGRAM[kind], "provider_family": family, "access_kind": "subscription"}
    assert _put(keys, {**default, "model_id": MODEL[kind]}).status_code == 200
    keys.execute("UPDATE hub.wg_agent_default SET model_id = 'gone-model' WHERE wg_id = %s", keys.bill.scene.wg)
    _asking, session = ops.session()
    body = test_task_capture._body(ops, session, f"hub/{new_id()}")[0]
    before = keys.rows("SELECT count(*) FROM hub.task")
    response = ops.register(body)
    assert (response.status_code, response.json()["detail"]) == (400, {"pointers": ["/model_id"]})
    assert keys.rows("SELECT count(*) FROM hub.task") == before


def test_a_repeated_capture_gets_its_first_answer_whatever_the_default_says_since(keys: Keys) -> None:
    """The hub holds the registration already: its repetition captures nothing anew, so nothing is chosen for it."""
    ops = keys.bill.meter.ops
    _repo(ops)
    _asking, session = ops.session()
    body, task = test_task_capture._body(ops, session, f"hub/{new_id()}")
    assert ops.register(body).json()["state"] == "accepted"
    kept = _pin(keys, task)
    assert _put(keys, {**CODEX_LOGIN, "model_id": MODEL[SECOND]}).status_code == 200
    keys.execute("UPDATE hub.wg_agent_default SET model_id = 'gone-model' WHERE wg_id = %s", keys.bill.scene.wg)
    response = ops.register(body)
    assert response.status_code == 200, response.text
    assert (response.json()["state"], response.json()["replayed"]) == ("accepted", True)
    assert _pin(keys, task) == kept


def test_while_the_switch_is_off_a_captured_task_is_not_pinned(keys: Keys) -> None:
    root, now = keys.hub.config.platform_root_key, keys.hub.clock()
    with keys.hub.pool.connection() as connection:
        found = requests.combination(connection, UUID(new_id()), root_key=root, switches=OFF, now=now)
        assert found == (None, None)
        settings.unbind()
        features = keys.hub.config.features
        assert requests.combination(connection, UUID(new_id()), root_key=root, switches=features, now=now) == found


# --- a subagent ---


@both
def test_a_subagent_that_names_no_model_takes_part_in_the_same_choice(keys: Keys, kind: str) -> None:
    """At every depth: the child runs the other program while that has the better free subscription, on its parent's
    device here, whose runner learns the child's program from the answer; one that names a model runs the task's."""
    mine = _shared(keys, kind, 10)
    task, session = _new(keys)
    assert _pin(keys, task) == (PROGRAM[kind], "subscription", True)
    _working(keys, session)
    _mark(keys, mine)
    better = _shared(keys, OTHER[kind], 0)
    answer = _subagent(keys, session)
    child = answer["child_session_id"]
    assert _runs(keys, child) == (PROGRAM[OTHER[kind]], None, keys.device.id)
    assert _order(keys, child)[:3] == ("subscription", SHARED, better)
    entry = {item["session_id"]: item for item in keys.state(keys.device)["sessions"]}[child]
    if OTHER[kind] == SECOND:
        assert answer["child_program"] == {"agent_program": CODEX, "program": entry["program"]}
        assert answer["child_model"]["model_id"] == entry["program"]["model_id"]
    else:
        assert "child_program" not in answer  # the first program: the runner's own
        assert entry.get("agent_program") in (None, PROGRAM[FIRST])
    # a child of the child, by the task's choice as well
    _working(keys, child)
    assert _runs(keys, _subagent(keys, child)["child_session_id"])[0] == PROGRAM[OTHER[kind]]
    # the model of the task's program is named: the task's program
    named = _subagent(keys, session, child_model=MODEL[kind])
    assert _runs(keys, named["child_session_id"])[0] is None


@both
def test_a_subagent_of_another_program_runs_its_familys_default_and_not_the_tasks_model(keys: Keys, kind: str) -> None:
    """Its own combination names no model, and the task's belongs to the task's program (`access.OWN_PROGRAM`): the
    device state and the access decision name the default of the child's family (none for the first program, whose
    subscription has its own) - also for a model of the task that the child's family has."""
    mine = _shared(keys, kind, 10)
    task, session = _new(keys)
    _working(keys, session)
    _mark(keys, mine)
    _shared(keys, OTHER[kind], 0)
    child = _subagent(keys, session)["child_session_id"]
    assert _runs(keys, child)[:2] == (PROGRAM[OTHER[kind]], None)
    default = FAMILY_DEFAULTS["openai"] if OTHER[kind] == SECOND else None
    for model in (MODEL[kind], ASTRA if OTHER[kind] == SECOND else MODEL[FIRST]):
        keys.execute("UPDATE hub.task SET model_id = %s, model_by_role = true WHERE id = %s", model, task)
        [entry] = [item for item in keys.state(keys.device)["sessions"] if item["session_id"] == child]
        assert entry["model_id_pref"] == default
        with keys.hub.pool.connection() as connection:
            facts = facts_of(connection, child, keys.hub.clock(), keys.hub.config.platform_root_key)
        assert facts is not None
        assert facts.model == default


@both
def test_a_subagent_keeps_the_tasks_program_while_that_is_the_better_one_or_was_named(keys: Keys, kind: str) -> None:
    _shared(keys, kind, 10)
    _task, session = _new(keys)
    _working(keys, session)
    other = _shared(keys, OTHER[kind], 60)
    assert _runs(keys, _subagent(keys, session)["child_session_id"])[0] is None
    # nothing of the other program is free
    _mark(keys, other)
    assert _runs(keys, _subagent(keys, session)["child_session_id"])[0] is None
    # a person named the program: its subagents keep it, whatever the other one has free
    _lifted(keys, other)
    _shared(keys, OTHER[kind], 0)
    program, family = (CODEX, "openai") if kind == SECOND else (PROGRAM[FIRST], "claude")
    _task, session = _new(keys, agent_program=program, provider_family=family, access_kind="subscription")
    assert _runs(keys, _subagent(keys, _working(keys, session))["child_session_id"])[0] is None


def test_a_subagent_of_a_task_on_dfx_access_never_chooses(keys: Keys) -> None:
    _dfx(keys)
    _features(keys, keys.device, *RUNS)
    task, session = _new(keys)
    assert _pin(keys, task) == (PROGRAM[FIRST], "platform", True)
    _shared(keys, SECOND, 0)
    assert _runs(keys, _subagent(keys, _working(keys, session))["child_session_id"])[0] is None


@both
@pytest.mark.parametrize("by_role", [False, True])
def test_a_model_of_the_task_keeps_its_subagents_only_when_a_person_named_it(
    keys: Keys, kind: str, by_role: bool
) -> None:
    """ADR-641 section 2: a task's chosen model is its subagents'; one the hub gave it by its role is a preference of
    the task's own program and names nothing."""
    mine = _shared(keys, kind, 10)
    task, session = _new(keys)
    _working(keys, session)
    keys.execute("UPDATE hub.task SET model_id = %s, model_by_role = %s WHERE id = %s", MODEL[kind], by_role, task)
    _mark(keys, mine)
    _shared(keys, OTHER[kind], 0)
    chosen = _runs(keys, _subagent(keys, session)["child_session_id"])[0]
    assert chosen == (PROGRAM[OTHER[kind]] if by_role else None)


@both
@pytest.mark.parametrize("refused", [True, False])
def test_a_subagent_leaves_a_subscription_that_refuses_the_role_model_of_its_task(
    keys: Keys, kind: str, refused: bool
) -> None:
    """On its task's program the subagent would run the model its parent is bound to or the task's role model; a
    refusal of another model keeps it there."""
    _role_model(keys, MODEL[kind])
    mine = _shared(keys, kind, 10)
    _task, session = _new(keys)
    _working(keys, session)
    _mark(keys, mine, limits.REFUSED_MODEL, model=MODEL[kind] if refused else "another-model")
    _shared(keys, OTHER[kind], 60)  # less than half of 90: the parent runs on the first one
    chosen = _runs(keys, _subagent(keys, session)["child_session_id"])[0]
    assert chosen == (PROGRAM[OTHER[kind]] if refused else None)


@both
def test_a_subagent_leaves_a_subscription_that_refuses_the_model_it_runs_unnamed(keys: Keys, kind: str) -> None:
    """Without a role model its program allows, a subagent of the second program runs its family's default by name,
    whatever its parent is bound to; the default of a first-program subscription has no name a refusal could hold."""
    _role_model(keys, NO_ROLE)
    default = FAMILY_DEFAULTS.get(FAMILY[kind])
    mine = _shared(keys, kind, 10)
    _task, session = _new(keys)
    _working(keys, session)
    _mark(keys, mine, limits.REFUSED_MODEL, model=default or MODEL[kind])
    _shared(keys, OTHER[kind], 60)  # less than half of 90: the parent runs on the first one
    chosen = _runs(keys, _subagent(keys, session)["child_session_id"])[0]
    assert chosen == (PROGRAM[OTHER[kind]] if default else None)


@both
@pytest.mark.parametrize("access", ["shared", "own"])
def test_a_subagent_leaves_a_subscription_whose_week_of_its_parents_model_is_used_up(
    keys: Keys, kind: str, access: str
) -> None:
    """The model its parent is bound to is required, so its week counts for an own subscription too; the second
    program's models have none."""
    _role_model(keys, MODEL[kind])
    held = _own if access == "own" else _shared
    mine = held(keys, kind, 10)
    _task, session = _new(keys)
    _working(keys, session)
    _week_used(keys, kind, mine, access)
    held(keys, OTHER[kind], 60)  # less than half of 90: the parent runs on the first one
    chosen = _runs(keys, _subagent(keys, session)["child_session_id"])[0]
    assert chosen == (PROGRAM[OTHER[kind]] if kind == FIRST else None)


@both
def test_a_subagent_of_a_test_workgroup_keeps_the_program_of_its_tasks_one_vm(keys: Keys, kind: str) -> None:
    """ADR-112, ADR-3028: every session of the task shares one VM, and a VM holds the sessions of one program."""
    mine = _shared(keys, kind, 10)
    _task, session = _new(keys)
    _working(keys, session)
    _one_vm_per_task(keys)
    _mark(keys, mine)
    _shared(keys, OTHER[kind], 0)
    assert _runs(keys, _subagent(keys, session)["child_session_id"])[0] is None


@both
@pytest.mark.parametrize("beside", [True, False])
def test_a_subagent_that_leaves_the_tasks_program_goes_where_the_winning_subscription_opens(
    keys: Keys, kind: str, beside: bool
) -> None:
    """Both devices run both programs, and the runner of one of them refused the subscription that won: the child goes
    to the other one, whether that is its parent's (`beside`) or not."""
    mine = _shared(keys, kind, 10)
    _task, session = _new(keys)
    _working(keys, session)
    _elsewhere(keys)
    _mark(keys, mine)
    better = _shared(keys, OTHER[kind], 0)
    takes, refuses = (keys.device, keys.issuer) if beside else (keys.issuer, keys.device)
    _refused(keys, better, refuses)
    child = _subagent(keys, session)["child_session_id"]
    assert _runs(keys, child) == (PROGRAM[OTHER[kind]], None, takes.id)
    assert _order(keys, child)[:3] == ("subscription", SHARED, better)


@both
def test_a_subagent_keeps_the_tasks_program_while_no_device_of_the_winning_subscription_has_room(
    keys: Keys, kind: str
) -> None:
    """Never on a device that cannot open the subscription, and no wait for the one that can."""
    mine = _shared(keys, kind, 10)
    _task, session = _new(keys)
    _working(keys, session)
    _elsewhere(keys)
    _desk(keys).online(keys.issuer, {**ROOM, "memory_free_mib": 0})
    _mark(keys, mine)
    _refused(keys, _shared(keys, OTHER[kind], 0), keys.device)
    assert _runs(keys, _subagent(keys, session)["child_session_id"])[0] is None


@pytest.mark.parametrize("reads", [False, True])
def test_a_child_of_the_second_program_stays_only_with_a_parent_whose_runner_starts_it(keys: Keys, reads: bool) -> None:
    """ADR-1027 section 6: a runner before `child.program` would start the first program on the second one's order, so
    the child of a second-program task goes to the other device, whose state names its program."""
    _shared(keys, SECOND, 10)
    _task, session = _new(keys)
    _working(keys, session)
    if not reads:
        _features(keys, keys.device, *(name for name in RUNS if name != CHILD_PROGRAM))
        _features(keys, keys.issuer, *RUNS)
        _desk(keys).online(keys.issuer, ROOM)
    answer = _subagent(keys, session)
    child = answer["child_session_id"]
    assert _runs(keys, child) == (None, None, keys.device.id if reads else keys.issuer.id)
    assert ("child_program" in answer, answer.get("child_elsewhere", False)) == (reads, not reads)
    if reads:
        entry = {item["session_id"]: item for item in keys.state(keys.device)["sessions"]}[child]
        assert answer["child_program"] == {"agent_program": entry["agent_program"], "program": entry["program"]}


@pytest.mark.parametrize(
    ("kind", "runs", "beside"),
    [(FIRST, True, False), (FIRST, False, False), (FIRST, False, True), (SECOND, True, False)],
)
def test_the_next_attempt_of_a_chosen_subagent_keeps_its_program_while_a_device_runs_it(
    keys: Keys, kind: str, runs: bool, beside: bool
) -> None:
    """A device that refuses the child for lack of room: its next attempt runs the same program on another device, or
    on its parent's once that takes a child placed later (`subagent.beside`, ADR-2928); only where no such device could
    ever run that program - every one runs the first - it is an ordinary child of the task."""
    mine = _shared(keys, kind, 10)
    _task, session = _new(keys)
    _working(keys, session)
    _mark(keys, mine)
    _shared(keys, OTHER[kind], 0)
    child = _subagent(keys, session)["child_session_id"]
    assert _runs(keys, child)[0] == PROGRAM[OTHER[kind]]
    skipped = () if runs else (CODEX_RUNTIME,)
    _features(keys, keys.issuer, *(name for name in RUNS if name not in skipped))
    _desk(keys).online(keys.issuer, ROOM)
    _features(keys, keys.device, *RUNS, *((SUBAGENT_BESIDE,) if beside else ()))
    _desk(keys).walk(child, "vm_assigning")
    _desk(keys).transition(child, "failed", "capacity_exhausted")
    [(attempt,)] = keys.rows("SELECT id::text FROM hub.session WHERE retry_of = %s", child)
    program, model, _device = _runs(keys, attempt)
    assert (program, model) == ((PROGRAM[OTHER[kind]] if runs or beside else None), None)


def _turned_away(keys: Keys, kind: str, *refuse: Any) -> tuple[str, str, str]:
    """A subagent the hub chose the other program for starts beside its parent, whose device then has no room for it;
    the other device has room and runs both programs, and the runners of `refuse` refused the subscription that won.
    `(the winning subscription, the child, its next attempt)`."""
    mine = _shared(keys, kind, 10)
    _task, session = _new(keys)
    _working(keys, session)
    _mark(keys, mine)
    better = _shared(keys, OTHER[kind], 0)
    child = _subagent(keys, session)["child_session_id"]
    assert _runs(keys, child) == (PROGRAM[OTHER[kind]], None, keys.device.id)
    for device in (keys.issuer, keys.device):
        _features(keys, device, *RUNS, SUBAGENT_BESIDE)
    _desk(keys).online(keys.issuer, ROOM)
    _refused(keys, better, *refuse)
    _desk(keys).walk(child, "vm_assigning")
    _desk(keys).transition(child, "failed", "capacity_exhausted")
    [(attempt,)] = keys.rows("SELECT id::text FROM hub.session WHERE retry_of = %s", child)
    return better, child, attempt


@both
@pytest.mark.parametrize("anywhere", [False, True])
def test_the_next_attempt_of_a_chosen_subagent_waits_for_a_device_that_opens_its_subscription(
    keys: Keys, monkeypatch: pytest.MonkeyPatch, kind: str, anywhere: bool
) -> None:
    """The one device with room runs the program and does not open the subscription that wins: neither the attempt at
    once nor the one from the queue goes there. It starts where the subscription opens as soon as that has room."""
    better, _child, attempt = _turned_away(keys, kind, keys.issuer)
    assert _runs(keys, attempt) == (PROGRAM[OTHER[kind]], None, None)
    hub, wg = _desk(keys).hub.app.state.hub, UUID(_desk(keys).wg)
    monkeypatch.setattr(load, "child_anywhere", lambda: anywhere)
    assert reschedule.reschedule(hub, [wg]) == 0
    assert _runs(keys, attempt)[2] is None
    keys.hub.clock.advance(1)
    _desk(keys).online(keys.device, ROOM)
    assert reschedule.reschedule(hub, [wg]) == 1
    assert _runs(keys, attempt) == (PROGRAM[OTHER[kind]], None, keys.device.id)
    assert _order(keys, attempt)[:3] == ("subscription", SHARED, better)


@both
def test_the_next_attempt_of_a_chosen_subagent_starts_at_once_where_its_subscription_opens(
    keys: Keys, kind: str
) -> None:
    better, _child, attempt = _turned_away(keys, kind)
    assert _runs(keys, attempt) == (PROGRAM[OTHER[kind]], None, keys.issuer.id)
    assert _order(keys, attempt)[:3] == ("subscription", SHARED, better)


@both
def test_the_next_attempt_of_a_chosen_subagent_runs_the_tasks_program_where_no_device_opens_its_own(
    keys: Keys, kind: str
) -> None:
    _better, _child, attempt = _turned_away(keys, kind, keys.device, keys.issuer)
    assert _runs(keys, attempt)[0] is None


@both
@pytest.mark.parametrize("anywhere", [False, True])
def test_a_waiting_attempt_of_a_chosen_subagent_is_placed_once_no_device_opens_its_subscription(
    keys: Keys, monkeypatch: pytest.MonkeyPatch, kind: str, anywhere: bool
) -> None:
    """The attempt waits for the one device that opens the subscription until that one's runner refuses it as well:
    then no wait would end it, so it is placed as before and its access decision names what is missing."""
    better, _child, attempt = _turned_away(keys, kind, keys.issuer)
    hub, wg = _desk(keys).hub.app.state.hub, UUID(_desk(keys).wg)
    monkeypatch.setattr(load, "child_anywhere", lambda: anywhere)
    assert reschedule.reschedule(hub, [wg]) == 0
    assert _runs(keys, attempt) == (PROGRAM[OTHER[kind]], None, None)
    _refused(keys, better, keys.device)
    assert reschedule.reschedule(hub, [wg]) == 1
    assert _runs(keys, attempt) == (PROGRAM[OTHER[kind]], None, keys.issuer.id)
    assert _order(keys, attempt)[0] is None


@both
def test_a_chosen_subagent_keeps_its_program_while_a_device_that_takes_attempts_opens_a_subscription(
    keys: Keys, kind: str
) -> None:
    """The freer subscription opens only on the parent's device, which takes no child placed later: it does not decide
    whether a device could ever start the attempt. The other device opens the second one, so the attempt waits for its
    room on that one."""
    mine = _shared(keys, kind, 10)
    _task, session = _new(keys)
    _working(keys, session)
    _mark(keys, mine)
    better = _shared(keys, OTHER[kind], 0)
    child = _subagent(keys, session)["child_session_id"]
    assert _runs(keys, child) == (PROGRAM[OTHER[kind]], None, keys.device.id)
    second = _shared(keys, OTHER[kind], 50)
    _elsewhere(keys)
    _desk(keys).online(keys.issuer, {**ROOM, "memory_free_mib": 0})
    _refused(keys, better, keys.issuer)
    _desk(keys).walk(child, "vm_assigning")
    _desk(keys).transition(child, "failed", "capacity_exhausted")
    [(attempt,)] = keys.rows("SELECT id::text FROM hub.session WHERE retry_of = %s", child)
    assert _runs(keys, attempt) == (PROGRAM[OTHER[kind]], None, None)
    keys.hub.clock.advance(1)
    _desk(keys).online(keys.issuer, ROOM)
    assert reschedule.reschedule(_desk(keys).hub.app.state.hub, [UUID(_desk(keys).wg)]) == 1
    assert _runs(keys, attempt) == (PROGRAM[OTHER[kind]], None, keys.issuer.id)
    assert _order(keys, attempt)[:3] == ("subscription", SHARED, second)


@both
def test_a_subagent_on_the_operators_pool_goes_to_the_platform_device_alone(keys: Keys, kind: str) -> None:
    """Review 2 of #3707: only a pooled record is free, which a platform device alone opens. Both devices run the
    program and announced the feature, and the parent's device, no platform device, is the emptier one: the child goes
    to the platform device all the same, and its next attempt waits for that one instead of the emptier other."""
    keys.execute("UPDATE hub.org SET platform_access = true WHERE id = %s", keys.org)
    mine = _shared(keys, OTHER[kind], 10)
    task, session = _new(keys)
    _working(keys, session)
    _mark(keys, mine)
    reader, desk = keys.bill.scene.reader.id, _desk(keys)
    pooled = _further(keys, reader, 0, fetched=keys.hub.clock(), orgs=[], pool=True, kind=kind)
    _grant_operator_subscriptions(keys, reader)
    for device, load_now in ((keys.device, (5, 5)), (keys.issuer, (60, 60))):
        _features(keys, device, *RUNS, PROGRAM_PERSONAL, SUBAGENT_BESIDE)
        desk.online(device, ROOM, load=load_now)
    _kind(keys, keys.issuer, "platform")
    child = _subagent(keys, session)["child_session_id"]
    assert _runs(keys, child) == (PROGRAM[kind], None, keys.issuer.id)
    assert _order(keys, child)[:3] == ("subscription", SHARED, pooled)
    desk.walk(child, "vm_assigning", device=keys.issuer)
    desk.transition(child, "failed", "capacity_exhausted", device=keys.issuer)
    [(attempt,)] = keys.rows("SELECT id::text FROM hub.session WHERE retry_of = %s", child)
    assert _runs(keys, attempt) == (PROGRAM[kind], None, None)  # the refusing device is none until its next heartbeat
    now = keys.hub.clock()
    with keys.hub.pool.connection() as connection:
        owner = UUID(keys.bill.scene.writer.id)
        read = load.inputs(
            connection, UUID(desk.wg), now, binding.online_window(), owner=owner, task=UUID(task), own=True
        )
        assert keys.device.id in {item.device_id for item in read.candidates}
        waiting = child_retry.waiting(connection, attempt)
        assert waiting is not None
        for found in (
            child_retry.candidates(connection, attempt, read.candidates, now),
            child_retry.waiting_candidates(connection, waiting, read.candidates, now),
        ):
            assert found is not None
            assert keys.device.id not in {item.device_id for item in found}


@both
def test_a_subagent_leaves_its_tasks_program_only_for_one_that_has_something_free(keys: Keys, kind: str) -> None:
    """Neither program is a default: with no access left at all the subagent stays with its task's program."""
    scene, config = keys.bill.scene, keys.hub.config
    asked = choice.Asked(
        UUID(scene.writer.id), UUID(keys.org), UUID(scene.wg), config.platform_root_key, keys.hub.clock()
    )
    family = combinations.OPENAI if kind == SECOND else combinations.CLAUDE
    found = combinations.find(PROGRAM[kind], family, "subscription")
    assert found is not None
    pinned = dataclasses.replace(found, by_hub=True)

    def chosen() -> str | None:
        with keys.hub.pool.connection() as connection:
            other = choice.for_child(connection, asked, pinned)
        return None if other is None else other.program

    assert chosen() is None
    record = _shared(keys, OTHER[kind], 10)
    assert chosen() == PROGRAM[OTHER[kind]]
    _mark(keys, record)
    assert chosen() is None


# --- the model and the Review 2 of a subagent ---


def _elsewhere(keys: Keys) -> None:
    """The other device runs both programs too and has room."""
    _features(keys, keys.issuer, *RUNS)
    _desk(keys).online(keys.issuer, ROOM)


def _entry(keys: Keys, session: str) -> dict[str, Any]:
    """The session's entry in the state of the device it runs on."""
    on = keys.issuer if _runs(keys, session)[2] == keys.issuer.id else keys.device
    return dict({item["session_id"]: item for item in keys.state(on)["sessions"]}[session])


@both
def test_a_review_subagent_runs_the_model_it_names_and_the_gates_count_it(
    keys: Keys, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    """The requested model is the one of the answer, of the device state and of the record the merge gates count, for a
    task of either program the hub chose."""
    _accepted(monkeypatch, accepted=True)
    _elsewhere(keys)
    _shared(keys, kind, 10)
    _shared(keys, OTHER[kind], 60)
    task, session = _new(keys)
    assert _pin(keys, task) == (PROGRAM[kind], "subscription", True)
    _working(keys, session)
    answer = _subagent(keys, session, child_model=ASTRA, child_profile="review")
    child = answer["child_session_id"]
    # its own combination only beside a task of the other program
    own, _model, device = _runs(keys, child)
    assert own == (CODEX if kind == FIRST else None)
    entry = _entry(keys, child)
    assert (entry["agent_program"], entry["program"]["model_id"], entry["model_required"]) == (CODEX, ASTRA, True)
    ran_on = keys.issuer if device == keys.issuer.id else keys.device
    desk, ops = _desk(keys), keys.bill.meter.ops
    desk.walk(child, "vm_assigning", "prompt_delivering", device=ran_on)
    desk.transition(child, "working", device=ran_on, model_access="subscription", model_id=ASTRA)
    sessions = ops.fleet.client(ops.device).get(f"/v1/device/tasks/{task}").json()["sessions"]
    ran = [item["model_id"] for item in sessions if item["session_id"] == child]
    assert ran == [ASTRA]
    assert a38_models.verdict(_record_of(ASTRA), ran)[0] == []
    _gates(keys.state(keys.device), ASTRA)
    assert _fallbacks(keys, task) == []


@both
def test_a_review_subagent_beside_its_parent_learns_the_model_it_names_from_the_answer(
    keys: Keys, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    """Only the parent's device is online: its runner starts the reviewer of a task of either program from the answer,
    which names the reviewer's program and the requested model, not the family's default (ADR-1882, second amendment of
    2026-12-29). Beside a task of the other program the reviewer has its own combination."""
    _accepted(monkeypatch, accepted=True)
    _shared(keys, kind, 10)
    _shared(keys, OTHER[kind], 60)
    task, session = _new(keys)
    assert _pin(keys, task) == (PROGRAM[kind], "subscription", True)
    _working(keys, session)
    answer = _subagent(keys, session, child_model=ASTRA, child_profile="review")
    child = answer["child_session_id"]
    own = (CODEX, ASTRA) if kind == FIRST else (None, None)
    assert _runs(keys, child) == (*own, keys.device.id)
    assert _fallbacks(keys, task) == []
    entry = _entry(keys, child)
    assert answer["child_program"] == {"agent_program": CODEX, "program": entry["program"]}
    assert entry["program"]["model_id"] == ASTRA
    assert answer["child_model"] == {"model_id": ASTRA, "required": True}


@pytest.mark.parametrize("named", [False, True])
def test_a_reviewer_brings_no_second_program_into_the_one_vm_of_a_test_workgroups_task(
    keys: Keys, monkeypatch: pytest.MonkeyPatch, named: bool
) -> None:
    """ADR-112, ADR-3028: a second-program task there gets a reviewer of its own program, but none on the base's
    model, which the first program runs - neither asked for by name nor as the fallback of a used-up subscription."""
    _accepted(monkeypatch, accepted=True)
    _shared(keys, FIRST, 60)
    login = _shared(keys, SECOND, 10)
    task, session = _new(keys)
    assert _pin(keys, task) == (CODEX, "subscription", True)
    _working(keys, session)
    _one_vm_per_task(keys)
    review = {"child_model": ASTRA, "child_profile": "review"}
    assert _runs(keys, _subagent(keys, session, **review)["child_session_id"]) == (None, None, keys.device.id)
    if named:
        review["child_model"] = FABLE
    else:
        _mark(keys, login)
    ops = keys.bill.meter.ops
    answer = ops.register({**ops.request(session, "subagent.request"), **review}).json()
    assert (answer["state"], answer["error_code"]) == ("denied", "model_not_allowed")
    assert "child_session_id" not in answer
    assert keys.rows("SELECT count(*) FROM hub.session_combination") == [(0,)]
    assert _fallbacks(keys, task) == []


@both
@pytest.mark.parametrize("reason", ["credential", "quota", "start_failed"])
def test_review_2_falls_back_for_a_task_of_either_program_by_the_same_reasons(
    keys: Keys, monkeypatch: pytest.MonkeyPatch, kind: str, reason: str
) -> None:
    """The reviewer runs the base's model on the first program and the task keeps why, so every gate counts it."""
    _accepted(monkeypatch, accepted=True)
    _elsewhere(keys)
    _shared(keys, FIRST, 10)
    family = "openai" if kind == SECOND else "claude"
    named = {"agent_program": PROGRAM[kind], "provider_family": family, "access_kind": "subscription"}
    login = None if reason == "credential" else _shared(keys, SECOND, 10)
    task, session = _new(keys, **named)
    _working(keys, session)
    review = {"child_model": ASTRA, "child_profile": "review"}
    if reason == "quota":
        assert login is not None
        _mark(keys, login)
    elif reason == "start_failed":
        failed = _subagent(keys, session, **review)["child_session_id"]
        on = keys.issuer if _runs(keys, failed)[2] == keys.issuer.id else keys.device
        _desk(keys).walk(failed, "vm_assigning", device=on)
        _desk(keys).transition(failed, "failed", "sandbox_failed", device=on)
    child = _subagent(keys, session, **review)["child_session_id"]
    # the pin of a first-program task allows the base's model, beside the other program the reviewer has its own
    assert _runs(keys, child)[:2] == ((PROGRAM[FIRST], FABLE) if kind == SECOND else (None, None))
    assert keys.rows("SELECT requested_model FROM hub.session WHERE id = %s", child) == [(FABLE,)]
    entry = _entry(keys, child)
    assert (entry["agent_program"], entry["model_id_pref"], entry["model_required"]) == (PROGRAM[FIRST], FABLE, True)
    assert "program" not in entry
    assert _order(keys, child)[:2] == ("subscription", SHARED)
    assert _fallbacks(keys, task) == [(CODEX, ASTRA, FABLE, reason)]
    with keys.hub.pool.connection() as connection:
        assert review2_fallback.models_of_tasks(connection, [task]) == {task: FABLE}


@pytest.mark.parametrize("accepted", [False, True])
@pytest.mark.parametrize("access", ["subscription", "api_key"])
@pytest.mark.parametrize("key", [False, True])
def test_a_reviewer_on_the_bases_model_runs_the_first_program_beside_a_task_of_the_second(
    keys: Keys, monkeypatch: pytest.MonkeyPatch, accepted: bool, access: str, key: bool
) -> None:
    """The hub names the base's model where no reviewer can run the preferred one: the request then names it itself.
    The reviewer keeps the access kind of its task while the owner holds an API key of the first program, and is never
    on DFX access; any other model of the first program and any other subagent stay refused."""
    _accepted(monkeypatch, accepted=accepted)
    _dfx(keys)
    _features(keys, keys.device, *RUNS)
    if key:
        _record(keys, keys.bill.scene.writer.id, KEYS[FIRST])
    _task, session = _new(keys, agent_program=CODEX, provider_family="openai", access_kind=access)
    _working(keys, session)
    child = _subagent(keys, session, child_model=FABLE, child_profile="review")["child_session_id"]
    expected = "api_key" if key and access == "api_key" else "subscription"
    assert keys.rows(
        "SELECT agent_program, access_kind, model_id FROM hub.session_combination WHERE session_id = %s", child
    ) == [(PROGRAM[FIRST], expected, FABLE)]
    ops = keys.bill.meter.ops
    for model, profile in ((MODEL[FIRST], "review"), (FABLE, "development")):
        body = {**ops.request(session, "subagent.request"), "child_model": model, "child_profile": profile}
        answer = ops.register(body).json()
        assert (answer["state"], answer["error_code"]) == ("rejected", "params_invalid")


def _on_dfx_by_its_model(keys: Keys) -> tuple[str, str]:
    """`(task, working main session)` of a task that names nothing but the further model of DFX access, which pins it
    to `claude-code`/`openrouter`/`platform` (`pinning.of_model`, ADR-1027 amendment of 2026-12-31)."""
    _dfx(keys)
    _features(keys, keys.device, *RUNS)
    task, session = _new(keys, model_id=FLASH_1214)
    assert _pinned(keys, task) == [(PROGRAM[FIRST], "openrouter", "platform")]
    _working(keys, session)
    return task, session


def test_only_the_review_2_reviewer_of_a_task_pinned_to_dfx_access_leaves_that_access(
    keys: Keys, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR-1027 section 6 with ADR-1882: a task its model pinned to DFX access is a task of the first program, so the
    subagent with the rights profile `review` that names the preferred Review 2 model runs the accepted second program
    with a combination of its own. Every other subagent keeps the task's pin: one that names no model runs on DFX
    access, and a model of another family is refused by the hub (`params_invalid`) - the preferred model under another
    profile, and a Claude model under either profile. The task itself keeps its pin."""
    _accepted(monkeypatch, accepted=True)
    _shared(keys, SECOND, 10)
    task, session = _on_dfx_by_its_model(keys)
    child = _subagent(keys, session, child_model=ASTRA, child_profile="review")["child_session_id"]
    assert keys.rows(
        "SELECT agent_program, provider_family, access_kind, model_id FROM hub.session_combination"
        " WHERE session_id = %s",
        child,
    ) == [(CODEX, "openai", "subscription", ASTRA)]
    assert _fallbacks(keys, task) == []
    ops = keys.bill.meter.ops
    for model, profile in ((ASTRA, "development"), (FABLE, "review"), (MODEL[FIRST], "development")):
        body = {**ops.request(session, "subagent.request"), "child_model": model, "child_profile": profile}
        answer = ops.register(body).json()
        assert (answer["state"], answer["error_code"]) == ("rejected", "params_invalid"), (model, profile)
    plain = _subagent(keys, session)["child_session_id"]
    assert _runs(keys, plain)[:2] == (None, None)
    assert _order(keys, plain)[0] == "platform"
    named = _subagent(keys, session, child_model=FLASH_1214, child_profile="review")["child_session_id"]
    assert _runs(keys, named)[:2] == (None, None)
    assert _pinned(keys, task) == [(PROGRAM[FIRST], "openrouter", "platform")]
    assert keys.rows("SELECT count(*) FROM hub.session_combination") == [(1,)]


def test_a_task_pinned_to_dfx_access_gets_no_reviewer_on_the_bases_model(
    keys: Keys, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Where the preferred Review 2 model cannot be used - nobody holds a subscription of its family here - the hub
    falls back to the base's `review2_model` under the task's own pin (ADR-1882 amendment of 2026-12-23). The pin to DFX
    access allows no Claude model, so the hub refuses the request and starts no reviewer on another access: such a task
    never moves to a Claude access."""
    _accepted(monkeypatch, accepted=True)
    task, session = _on_dfx_by_its_model(keys)
    ops = keys.bill.meter.ops
    body = {**ops.request(session, "subagent.request"), "child_model": ASTRA, "child_profile": "review"}
    answer = ops.register(body).json()
    assert (answer["state"], answer["error_code"]) == ("rejected", "params_invalid")
    assert "child_session_id" not in answer
    assert keys.rows("SELECT count(*) FROM hub.session_combination") == [(0,)]
    assert _fallbacks(keys, task) == []
    assert _pinned(keys, task) == [(PROGRAM[FIRST], "openrouter", "platform")]
